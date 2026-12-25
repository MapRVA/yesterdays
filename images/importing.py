"""Creating images from uploaded files, and the staged (PreCollection) pipeline.

Direct imports and staged imports both end in ``create_image_from_staged_file``.
A staged import goes through these stages:

1. ``allocate_pre_images`` creates one ``uploading`` PreImage row per upload
   slot, in the order the client listed them. The row ids fix the import
   order, so uploads and commits may then finish in any order.
2. The client uploads each file straight to R2 at ``pre/<uuid><ext>`` and
   ``commit_pre_image`` fills in its metadata, marking it ``ready``.
3. Staff reserve and review batches (``reserve_batch``, ``submit_batch``).
   Discards are deleted and tombstoned; keeps are queued.
4. ``promote_ready_images`` moves kept images into the target Collection,
   strictly in PreImage id order, stopping at the first image that is still
   uploading or undecided. A Collection has at most one PreCollection, so its
   queue and its PreCollection's are the same.
"""

import logging
import mimetypes
import os
import time
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Count, F, Q
from django.utils import timezone

from subjects.models import Subject

# images.tasks imports this module too; importing the module (not names from
# it) lets either one load first.
from . import tasks
from .models import (
    Collection,
    Image,
    License,
    PreCollection,
    PreImage,
    RejectedPreImage,
    ReviewBatch,
    SubjectMapping,
    SubjectMappingActivity,
)

logger = logging.getLogger(__name__)

# Image fields a staged image carries over unchanged on promotion.
PROMOTED_FIELDS = (
    "title",
    "description",
    "license",
    "original_url",
    "creator",
    "ref",
    "original_date",
    "edtf_date",
    "rotation",
    "mirror",
    "region",
    "source_point",
)

PROMOTION_ERROR_MAX_LENGTH = 2000


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def extension_for(content_type):
    """File extension for an upload's MIME type (``.jpg`` rather than ``.jpe``)."""
    ext = mimetypes.guess_extension(content_type.split(";")[0].strip()) or ""
    if ext in (".jpe", ".jpeg"):
        ext = ".jpg"
    return ext


def original_key(image_id, src_key):
    """Permanent R2 key for an image's original, keeping the upload's extension."""
    return f"images/{image_id}/original{os.path.splitext(src_key)[1]}"


def commit_fields(data):
    """Image/PreImage field values from validated import-commit metadata."""
    license_ = None
    if data.get("license_name"):
        # The serializer already verified the license exists.
        license_ = License.objects.get(name__iexact=data["license_name"])
    return {
        "title": data["title"],
        "original_url": data.get("source_url") or None,
        "description": data.get("description") or None,
        "creator": data.get("creator") or None,
        "ref": data.get("reference_id") or None,
        "original_date": data["original_date"],
        "edtf_date": data["edtf_date"],
        "license": license_,
        "rotation": data.get("rotation", 0),
        "mirror": data.get("mirror", "none"),
        "region": data.get("region"),
    }


def create_image_from_staged_file(*, collection, src_key, fields, subjects, user, r2):
    """Create an Image from an uploaded file and copy it to its permanent key.

    Must run inside a transaction. The Image is created with an empty
    permalink, then saved again once the copy lands, so the post_save signal
    queues exactly one process_image (on commit) and keeps the collection
    stats current. On failure the copied object, if any, is deleted before
    re-raising.
    """
    image = Image.objects.create(collection=collection, permalink="", **fields)

    for idx, subject in enumerate(subjects):
        SubjectMapping.objects.create(image=image, subject=subject, order=idx)
        if user is not None:
            SubjectMappingActivity.objects.create(
                user=user,
                image=image,
                subject=subject,
                action=SubjectMappingActivity.ACTION_ADDED,
            )

    dest_key = original_key(image.id, src_key)
    try:
        image.permalink = r2.copy_object(src_key, dest_key)
        image.save(update_fields=["permalink"])
    except Exception:
        try:
            r2.delete_file(dest_key)
        except Exception:
            logger.warning(
                "Failed to clean up orphan copy at %s", dest_key, exc_info=True
            )
        raise
    return image


def pending_staged_images(collection_id):
    """Every staged image still waiting to enter a Collection, in queue order."""
    return PreImage.objects.filter(
        pre_collection__target_collection_id=collection_id
    ).order_by("id")


def delete_pre_images(queryset):
    """Delete staged images and, once the transaction commits, their R2 files."""
    rows = list(queryset.only("id", "uuid", "r2_key"))
    if not rows:
        return 0
    keys = [key for row in rows for key in row.r2_keys]
    PreImage.objects.filter(pk__in=[row.pk for row in rows]).delete()
    transaction.on_commit(lambda: tasks.delete_r2_keys.delay(keys))
    return len(rows)


def annotate_queue_counts(queryset):
    """Annotate PreCollections with how many of their images are in each state."""
    undecided_ready = Q(images__status=PreImage.STATUS_READY, images__keep__isnull=True)
    return queryset.annotate(
        uploading_count=Count(
            "images", filter=Q(images__status=PreImage.STATUS_UPLOADING)
        ),
        undecided_count=Count("images", filter=undecided_ready),
        reserved_count=Count(
            "images", filter=undecided_ready & ReviewBatch.active_q("images__batch__")
        ),
        queued_count=Count("images", filter=Q(images__keep=True)),
        error_count=Count("images", filter=Q(images__promotion_error__gt="")),
    ).annotate(awaiting_review_count=F("undecided_count") - F("reserved_count"))


# ---------------------------------------------------------------------------
# Staging: allocate slots, then commit uploaded files
# ---------------------------------------------------------------------------


def allocate_pre_images(*, pre_collection, items, user, r2):
    """Create one ``uploading`` row per requested upload slot, in order.

    ``items`` are dicts with ``content_type`` and optionally ``reference_id``
    and ``source_url``. Returns a list parallel to ``items``: a PreImage, or
    None where the item matches a rejected image's tombstone. Allocations for
    a PreCollection (and so for its target Collection) are serialized, so each
    request's rows get consecutive positions in the queue.
    """
    target_id = pre_collection.target_collection_id
    refs = {item["reference_id"] for item in items if item.get("reference_id")}
    urls = {item["source_url"] for item in items if item.get("source_url")}
    rejected_refs, rejected_urls = set(), set()
    if refs or urls:
        for ref, url in RejectedPreImage.objects.filter(
            Q(ref__in=refs) | Q(original_url__in=urls),
            target_collection_id=target_id,
        ).values_list("ref", "original_url"):
            rejected_refs.add(ref)
            rejected_urls.add(url)

    expires_at = upload_slot_expiry()
    results, rows = [], []
    for item in items:
        ref = item.get("reference_id") or None
        url = item.get("source_url") or None
        if (ref and ref in rejected_refs) or (url and url in rejected_urls):
            results.append(None)
            continue
        row = PreImage(
            pre_collection=pre_collection,
            created_by=user,
            content_type=item["content_type"],
            ref=ref,
            original_url=url,
            upload_expires_at=expires_at,
        )
        row.r2_key = f"{PreImage.R2_PREFIX}{row.uuid}{extension_for(row.content_type)}"
        row.permalink = r2.get_public_url(row.r2_key)
        rows.append(row)
        results.append(row)

    with transaction.atomic():
        PreCollection.objects.select_for_update().get(pk=pre_collection.pk)
        # Rows are inserted in list order, so their ids follow it.
        PreImage.objects.bulk_create(rows)
    return results


def upload_slot_expiry():
    """When a slot allocated or renewed now is deleted if still uploading."""
    return timezone.now() + timedelta(hours=settings.PRECOLLECTION_UPLOAD_TTL_HOURS)


def renew_pre_image_slots(*, pre_collection, uuids, user):
    """Push back the expiry of ``user``'s open slots among ``uuids``.

    Yields ``(uuid, outcome)`` in request order. The outcome is the renewed
    PreImage, or ``COMMIT_ALREADY_COMMITTED`` / ``COMMIT_NOT_FOUND``.
    """
    rows = {
        row.uuid: row
        for row in PreImage.objects.filter(
            pre_collection=pre_collection, created_by=user, uuid__in=uuids
        )
    }
    expires_at = upload_slot_expiry()
    open_ids = [
        row.pk for row in rows.values() if row.status == PreImage.STATUS_UPLOADING
    ]
    # Filtered on status again so a slot committed meanwhile isn't touched.
    PreImage.objects.filter(pk__in=open_ids, status=PreImage.STATUS_UPLOADING).update(
        upload_expires_at=expires_at
    )
    for uuid in uuids:
        row = rows.get(uuid)
        if row is None:
            yield uuid, COMMIT_NOT_FOUND
        elif row.status != PreImage.STATUS_UPLOADING:
            yield uuid, COMMIT_ALREADY_COMMITTED
        else:
            row.upload_expires_at = expires_at
            yield uuid, row


COMMIT_READY = "ready"
COMMIT_NOT_FOUND = "not_found"
COMMIT_NOT_UPLOADED = "not_uploaded"
COMMIT_ALREADY_COMMITTED = "already_committed"
COMMIT_PREVIOUSLY_REJECTED = "previously_rejected"


def commit_pre_image(*, pre_collection, uuid, data, user, r2):
    """Attach metadata to an uploaded staged image, marking it ``ready``.

    The file stays where the client uploaded it; nothing is copied until the
    image is kept and promoted. Returns one of the ``COMMIT_*`` codes.
    """
    pre_image = PreImage.objects.filter(
        pre_collection=pre_collection, uuid=uuid, created_by=user
    ).first()
    if pre_image is None:
        return COMMIT_NOT_FOUND
    if pre_image.status != PreImage.STATUS_UPLOADING:
        return COMMIT_ALREADY_COMMITTED
    if r2.head_object(pre_image.r2_key) is None:
        return COMMIT_NOT_UPLOADED

    fields = commit_fields(data)
    if RejectedPreImage.matches(
        pre_collection.target_collection_id, fields["ref"], fields["original_url"]
    ):
        with transaction.atomic():
            delete_pre_images(PreImage.objects.filter(pk=pre_image.pk))
        return COMMIT_PREVIOUSLY_REJECTED

    with transaction.atomic():
        locked = (
            PreImage.objects.select_for_update()
            .filter(pk=pre_image.pk, status=PreImage.STATUS_UPLOADING)
            .first()
        )
        if locked is None:
            # A concurrent commit (or cancel) of the same slot got here first.
            return COMMIT_ALREADY_COMMITTED
        for name, value in fields.items():
            setattr(locked, name, value)
        locked.subject_ids = [subject.id for subject in data.get("subjects", [])]
        locked.status = PreImage.STATUS_READY
        locked.save()
        pk = locked.pk
        transaction.on_commit(lambda: tasks.generate_pre_image_thumbnail.delay(pk))
    return COMMIT_READY


# ---------------------------------------------------------------------------
# Review: reserve a batch, submit its decisions, or release it
# ---------------------------------------------------------------------------


class BatchError(Exception):
    """A review action that can't proceed; carries an HTTP status for views."""

    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def active_batch_for(pre_collection, user):
    return ReviewBatch.objects.filter(
        ReviewBatch.active_q(), pre_collection=pre_collection, reviewer=user
    ).first()


def reserve_batch(pre_collection, user, size):
    """Reserve the lowest-id reviewable images for ``user``.

    Returns the user's existing active batch on this PreCollection if there is
    one, a new batch, or None when nothing is available. Images whose batch
    has expired (or was released) are reservable again.
    """
    now = timezone.now()
    with transaction.atomic():
        existing = ReviewBatch.objects.filter(
            ReviewBatch.active_q(now=now),
            pre_collection=pre_collection,
            reviewer=user,
        ).first()
        if existing is not None:
            return existing

        ids = list(
            PreImage.objects.filter(
                pre_collection=pre_collection,
                status=PreImage.STATUS_READY,
                keep__isnull=True,
            )
            .filter(
                Q(batch__isnull=True)
                | Q(batch__submitted_at__isnull=False)
                | Q(batch__released_at__isnull=False)
                | Q(batch__expires_at__lte=now)
            )
            .order_by("id")
            # Concurrent reservations skip each other's rows instead of
            # waiting, so two reviewers never get overlapping batches.
            .select_for_update(skip_locked=True, of=("self",))
            .values_list("id", flat=True)[:size]
        )
        if not ids:
            return None

        batch = ReviewBatch.objects.create(
            pre_collection=pre_collection,
            reviewer=user,
            expires_at=now + timedelta(hours=settings.PRECOLLECTION_RESERVATION_HOURS),
        )
        PreImage.objects.filter(id__in=ids).update(batch=batch)
    return batch


@dataclass
class SubmitResult:
    kept: int
    discarded: int
    # Images earlier in the target's queue that must be uploaded or reviewed
    # before this batch's keeps can be imported.
    waiting_on: int


def submit_batch(batch_uuid, user, decisions):
    """Apply a reviewer's keep/discard decision for every image in a batch.

    ``decisions`` maps PreImage id to True (keep) or False (discard), and must
    cover exactly the batch's undecided images. Keeps are queued for
    promotion; discards are tombstoned and deleted.
    """
    now = timezone.now()
    with transaction.atomic():
        batch = (
            ReviewBatch.objects.select_for_update()
            .select_related("pre_collection")
            .filter(uuid=batch_uuid)
            .first()
        )
        if batch is None:
            raise BatchError("Batch not found.", status=404)
        if batch.reviewer_id != user.id:
            raise BatchError(
                "Only the reviewer who reserved this batch can submit it.", 403
            )
        if not batch.is_open:
            raise BatchError("This batch has already been submitted or released.")

        images = list(
            PreImage.objects.select_for_update().filter(batch=batch, keep__isnull=True)
        )
        if set(decisions) != {image.id for image in images}:
            raise BatchError(
                "This batch has changed since it was loaded: after it expired, "
                "some of its images were reserved by another reviewer. Reload "
                "the page to see what is left."
            )

        target_id = batch.pre_collection.target_collection_id
        keep_ids = [image.id for image in images if decisions[image.id]]
        discards = [image for image in images if not decisions[image.id]]

        PreImage.objects.filter(id__in=keep_ids).update(
            keep=True, decided_by=user, decided_at=now
        )
        RejectedPreImage.objects.bulk_create(
            [
                RejectedPreImage(
                    target_collection_id=target_id,
                    ref=image.ref,
                    original_url=image.original_url,
                    title=image.title,
                    rejected_by=user,
                )
                for image in discards
                if image.ref or image.original_url
            ]
        )
        delete_pre_images(PreImage.objects.filter(id__in=[i.id for i in discards]))

        batch.submitted_at = now
        batch.save(update_fields=["submitted_at"])

        # Always run the queue: even an all-discard batch can unblock keeps
        # queued behind it.
        transaction.on_commit(lambda: tasks.promote_staged_images.delay(target_id))

    waiting_on = 0
    if keep_ids:
        waiting_on = (
            pending_staged_images(target_id)
            .filter(id__lt=min(keep_ids))
            .exclude(status=PreImage.STATUS_READY, keep=True)
            .count()
        )
    return SubmitResult(
        kept=len(keep_ids), discarded=len(discards), waiting_on=waiting_on
    )


def release_batch(batch_uuid):
    """End a reservation early, returning its undecided images to the pool."""
    with transaction.atomic():
        batch = ReviewBatch.objects.select_for_update().filter(uuid=batch_uuid).first()
        if batch is None:
            raise BatchError("Batch not found.", status=404)
        if not batch.is_open:
            return batch
        batch.released_at = timezone.now()
        batch.save(update_fields=["released_at"])
        PreImage.objects.filter(batch=batch, keep__isnull=True).update(batch=None)
    return batch


# ---------------------------------------------------------------------------
# Promotion into the target Collection
# ---------------------------------------------------------------------------


def promote_pre_image(pre_image, collection, r2):
    """Create the Image for one kept staged image, then delete the staged copy."""
    subjects_by_id = Subject.objects.in_bulk(pre_image.subject_ids)
    subjects = [subjects_by_id[i] for i in pre_image.subject_ids if i in subjects_by_id]
    image = create_image_from_staged_file(
        collection=collection,
        src_key=pre_image.r2_key,
        fields={name: getattr(pre_image, name) for name in PROMOTED_FIELDS},
        subjects=subjects,
        user=pre_image.created_by,
        r2=r2,
    )
    delete_pre_images(PreImage.objects.filter(pk=pre_image.pk))
    return image


def promote_ready_images(collection_id, *, r2, limit, time_budget):
    """Promote kept images from the head of a Collection's staged queue.

    Holds a lock on the Collection row for the run, so promotions for one
    Collection happen one at a time and in PreImage id order; a second run
    waits for the first, then carries on with whatever is left. Stops at the
    first image that isn't ready and kept, so nothing is ever skipped. A
    failed promotion is recorded on the image and ends the run, leaving it at
    the head for the next attempt.

    Returns True when it stopped with promotable work left (the chunk limit or
    time budget ran out), False when the queue is empty or blocked.
    """
    deadline = time.monotonic() + time_budget
    with transaction.atomic():
        # NO KEY UPDATE, so inserts referencing the collection (new Images,
        # the stats upsert) aren't blocked by the lock.
        collection = (
            Collection.objects.select_for_update(no_key=True)
            .filter(pk=collection_id)
            .first()
        )
        if collection is None:
            return False

        promoted = 0
        while True:
            head = (
                pending_staged_images(collection_id)
                .select_related("created_by")
                .first()
            )
            if (
                head is None
                or head.status != PreImage.STATUS_READY
                or head.keep is not True
            ):
                return False
            if promoted >= limit or time.monotonic() > deadline:
                return True
            try:
                with transaction.atomic():
                    promote_pre_image(head, collection, r2)
            except Exception as e:
                logger.warning(
                    "Failed to promote staged image %s into collection %s",
                    head.pk,
                    collection_id,
                    exc_info=True,
                )
                PreImage.objects.filter(pk=head.pk).update(
                    promotion_error=str(e)[:PROMOTION_ERROR_MAX_LENGTH] or repr(e),
                    promotion_attempts=F("promotion_attempts") + 1,
                )
                return False
            promoted += 1
