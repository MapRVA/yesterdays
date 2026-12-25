"""Staff review of staged (PreCollection) imports.

Reviewers reserve a run of staged images, mark each keep or discard on one
page, and submit every decision at once. Kept images join the target
collection in import order; see images.importing for the queue itself.
"""

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count, Min, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from .. import importing
from ..models import PreCollection, PreImage, ReviewBatch
from ..validation import InvalidInput, parse_json_body

DECISION_VALUES = {"keep": True, "discard": False}


@staff_member_required
def precollection_list(request):
    """Queues with images left to review, with reservation and promotion status.

    Images still uploading count as left to review, so a queue is hidden only
    once every staged image has been decided.
    """
    pre_collections = list(
        importing.annotate_queue_counts(
            PreCollection.objects.select_related(
                "target_collection", "target_collection__source", "created_by"
            )
        )
        .filter(Q(undecided_count__gt=0) | Q(uploading_count__gt=0))
        .order_by("-created_at")
    )

    active_batches = list(
        ReviewBatch.objects.filter(ReviewBatch.active_q())
        .select_related("reviewer")
        .annotate(image_count=Count("images", filter=Q(images__keep__isnull=True)))
        .order_by("created_at")
    )
    batches_by_pc = {}
    for batch in active_batches:
        batches_by_pc.setdefault(batch.pre_collection_id, []).append(batch)

    # How far each PreCollection's first queued keep is from the head of its
    # target's queue: the images ahead of it that still need uploading or
    # review before it can be imported.
    first_keep = dict(
        PreImage.objects.filter(keep=True)
        .values("pre_collection_id")
        .annotate(first=Min("id"))
        .values_list("pre_collection_id", "first")
    )

    errors = list(
        PreImage.objects.exclude(promotion_error="")
        .select_related("pre_collection")
        .order_by("id")
    )

    rows = []
    for pc in pre_collections:
        batches = batches_by_pc.get(pc.id, [])
        waiting_on = 0
        if pc.id in first_keep:
            waiting_on = (
                importing.pending_staged_images(pc.target_collection_id)
                .filter(id__lt=first_keep[pc.id])
                .exclude(status=PreImage.STATUS_READY, keep=True)
                .count()
            )
        rows.append(
            {
                "pc": pc,
                "batches": batches,
                "my_batch": next(
                    (b for b in batches if b.reviewer_id == request.user.id), None
                ),
                "waiting_on": waiting_on,
            }
        )

    context = {
        "rows": rows,
        "errors": errors,
        "default_batch_size": settings.PRECOLLECTION_BATCH_SIZE,
        "max_batch_size": settings.PRECOLLECTION_BATCH_MAX,
        "reservation_hours": settings.PRECOLLECTION_RESERVATION_HOURS,
    }
    return render(request, "images/precollection_list.html", context)


@require_http_methods(["POST"])
@staff_member_required
def precollection_reserve(request, pk):
    """Reserve the next run of images for the requesting reviewer."""
    pre_collection = get_object_or_404(PreCollection, pk=pk)
    try:
        size = int(request.POST.get("size", settings.PRECOLLECTION_BATCH_SIZE))
    except ValueError:
        size = settings.PRECOLLECTION_BATCH_SIZE
    size = max(1, min(size, settings.PRECOLLECTION_BATCH_MAX))

    batch = importing.reserve_batch(pre_collection, request.user, size)
    if batch is None:
        messages.info(
            request, f"Nothing in “{pre_collection.name}” is ready for review."
        )
        return redirect("images:precollection_list")
    return redirect("images:precollection_batch_review", batch_uuid=batch.uuid)


@staff_member_required
def precollection_batch_review(request, batch_uuid):
    """The review page for one reserved batch."""
    batch = get_object_or_404(
        ReviewBatch.objects.select_related(
            "reviewer",
            "pre_collection",
            "pre_collection__target_collection",
            "pre_collection__target_collection__source",
        ),
        uuid=batch_uuid,
    )
    if not batch.is_open:
        messages.info(request, "That batch has already been submitted or released.")
        return redirect("images:precollection_list")

    images = list(batch.images.filter(keep__isnull=True).order_by("id"))
    read_only = batch.reviewer_id != request.user.id
    config = {
        "batchUuid": str(batch.uuid),
        "readOnly": read_only,
        "expiresAt": batch.expires_at.isoformat(),
        "submitUrl": reverse(
            "images:precollection_batch_submit", kwargs={"batch_uuid": batch.uuid}
        ),
        "listUrl": reverse("images:precollection_list"),
        "images": [
            {
                "id": image.id,
                "title": image.title,
                "thumbnail": image.thumbnail or image.permalink,
                "permalink": image.permalink,
                "date": image.original_date,
                "creator": image.creator or "",
                "ref": image.ref or "",
                "originalUrl": image.original_url or "",
                "description": image.description or "",
            }
            for image in images
        ],
    }
    context = {
        "batch": batch,
        "pre_collection": batch.pre_collection,
        "image_count": len(images),
        "read_only": read_only,
        "expired": not batch.is_active,
        "review_config": config,
    }
    return render(request, "images/precollection_batch_review.html", context)


@require_http_methods(["POST"])
def precollection_batch_submit(request, batch_uuid):
    """Apply a keep/discard decision for every image in a batch (JSON)."""
    if not request.user.is_authenticated:
        return JsonResponse(
            {"success": False, "error": "Authentication required"}, status=401
        )
    if not request.user.is_staff:
        return JsonResponse(
            {"success": False, "error": "Admin permissions required"}, status=403
        )

    try:
        data = parse_json_body(request)
        raw = data.get("decisions")
        if not isinstance(raw, dict):
            raise InvalidInput("decisions must be an object")
        decisions = {}
        for key, value in raw.items():
            if value not in DECISION_VALUES:
                raise InvalidInput("Every image must be marked keep or discard")
            decisions[int(key)] = DECISION_VALUES[value]
    except (InvalidInput, ValueError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    try:
        result = importing.submit_batch(batch_uuid, request.user, decisions)
    except importing.BatchError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=exc.status)

    summary = (
        f"Kept {result.kept} and discarded {result.discarded} "
        f"image{'' if result.kept + result.discarded == 1 else 's'}."
    )
    if result.kept and result.waiting_on:
        summary += (
            f" The kept images will be imported once the {result.waiting_on} "
            f"image{'' if result.waiting_on == 1 else 's'} ahead of them "
            "in the queue are uploaded and reviewed."
        )
    elif result.kept:
        summary += " The kept images are being imported now."
    messages.success(request, summary)

    return JsonResponse(
        {
            "success": True,
            "kept": result.kept,
            "discarded": result.discarded,
            "waiting_on": result.waiting_on,
            "redirect": reverse("images:precollection_list"),
        }
    )


@require_http_methods(["POST"])
@staff_member_required
def precollection_batch_release(request, batch_uuid):
    """End a reservation, returning its undecided images to the pool."""
    try:
        importing.release_batch(batch_uuid)
    except importing.BatchError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request, "Released the batch; its images can be reserved again."
        )
    return redirect("images:precollection_list")
