import json
import logging
import math

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.paginator import Paginator
from django.db import connection, transaction
from django.db.models import Avg, Case, Count, When
from django.db.models.functions import Coalesce
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_http_methods

from regions.models import Region

from ..embeddings import QUERY_VECTOR_SQL, VECTOR_SQL
from ..models import (
    CollectionContributorStats,
    CollectionRegionStats,
    CollectionStats,
    Comment,
    Image,
    ImageRating,
    ImageSkip,
    TileVersion,
)
from ..policies import (
    accessible_images_for,
    editable_images_for,
    georeferenceable_images_for,
    get_image_or_404,
    get_images_or_404,
    parse_image_ids,
)
from ..validation import (
    InvalidInput,
    parse_json_body,
    validate_text,
)
from .search import _get_text_embedding

logger = logging.getLogger(__name__)

# Try to import PostgreSQL search functions
try:
    from django.contrib.postgres.search import (
        SearchQuery,
        SearchRank,
        SearchVector,
        TrigramSimilarity,
    )

    HAS_POSTGRES_SEARCH = True
except ImportError:
    HAS_POSTGRES_SEARCH = False


# Defines the minimum zoom level at which a scale becomes visible.
# At a given zoom level, all images with a scale value greater than or equal to
# the determined scale for that zoom level will be displayed.
SCALE_VISIBILITY = {
    0: 5,  # Scale 5 and up visible from this zoom
    10: 4,  # Scale 4 and up visible from this zoom
    11: 3,  # Scale 3 and up visible from this zoom
    12: 2,  # Scale 2 and up visible from this zoom
    14: 1,  # Scale 1 and up visible from this zoom
}


def get_min_scale_for_zoom(z):
    """
    Determines the minimum image scale to display for a given map zoom level.
    Returns None if no scales should be visible at this zoom level.
    """
    min_scale_to_show = None
    for zoom_threshold, scale in sorted(SCALE_VISIBILITY.items()):
        if z >= zoom_threshold:
            min_scale_to_show = scale
        else:
            break  # Since zoom levels are sorted, no need to check further
    return min_scale_to_show


def _float_param(request, name):
    """Read a finite float query parameter, or None if unusable.

    Coerced here rather than in the template because these values land in
    a numeric position inside a JavaScript literal, where Django's HTML
    autoescaping is no defence — an uncoerced string would be an
    injection point. Rejects NaN and infinities too, which parse happily
    but aren't valid JS literals.
    """
    try:
        value = float(request.GET[name])
    except KeyError, TypeError, ValueError:
        return None
    return value if math.isfinite(value) else None


@xframe_options_exempt
def map_embed(request):
    """
    A view to display a map that can be embedded in other websites.
    Accepts query parameters to configure the map.
    """
    context = {
        "image_id": request.GET.get("image_id"),
        "collection_id": request.GET.get("collection_id"),
        "source_id": request.GET.get("source_id"),
        "subject_id": request.GET.get("subject_id"),
        "center_lng": _float_param(request, "center_lng"),
        "center_lat": _float_param(request, "center_lat"),
        "zoom_level": _float_param(request, "zoom_level"),
        "include_geocoder": request.GET.get("include_geocoder", "false").lower()
        == "true",
        "enable_scale_visibility": request.GET.get(
            "enable_scale_visibility", "false"
        ).lower()
        == "true",
        "zoom_to_contents": request.GET.get("zoom_to_contents", "true").lower()
        == "true",
        "geolocate": request.GET.get("geolocate", "false").lower() == "true",
        "hash": request.GET.get("hash", "false").lower() == "true",
        "map_id": request.GET.get("map_id", "embedded-map"),
    }
    return render(request, "images/map_embed.html", context)


def image_list(request):
    """List all images with filtering options"""
    images = (
        Image.objects.filter(collection__public=True, collection__source__public=True)
        .select_related("collection__source")
        .prefetch_related("georeferences")
    )

    # Filter by georeferencing status
    status = request.GET.get("status")
    if status == "pending":
        images = images.filter(georeferences__isnull=True, will_not_georef=False)
    elif status == "georeferenced":
        images = images.filter(georeferences__isnull=False).distinct()
    elif status == "will_not_georef":
        images = images.filter(will_not_georef=True)

    # Filter by difficulty
    difficulty = request.GET.get("difficulty")
    if difficulty in ["easy", "medium", "hard"]:
        images = images.filter(difficulty=difficulty)

    # Filter by collection
    collection_id = request.GET.get("collection")
    if collection_id:
        images = images.filter(collection_id=collection_id)

    # Pagination
    paginator = Paginator(images, 20)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    context = {
        "page_obj": page_obj,
        "status": status,
        "difficulty": difficulty,
        "collection_id": collection_id,
    }

    return render(request, "images/image_list.html", context)


@require_http_methods(["POST"])
def add_comment(request, image_id):
    """API endpoint to add a comment to an image"""
    if not request.user.is_authenticated:
        return JsonResponse(
            {"success": False, "error": "Authentication required"}, status=401
        )

    # Resolved through the policy, so an image the caller cannot see 404s the
    # same way a missing one does.
    image = get_image_or_404(editable_images_for(request.user), image_id)

    try:
        data = parse_json_body(request)
        comment_text = validate_text(
            data,
            "text",
            max_length=settings.COMMENT_MAX_LENGTH,
            required=True,
        )
    except InvalidInput as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    try:
        comment = Comment.objects.create(
            image=image, text=comment_text, commented_by=request.user
        )
    except Exception:
        logger.exception(
            "Comment failed for image %s (user %s)", image_id, request.user.pk
        )
        return JsonResponse(
            {"success": False, "error": "Unable to save this comment."}, status=500
        )

    return JsonResponse(
        {
            "success": True,
            "message": "Comment added successfully",
            "comment_id": comment.id,
        },
        status=201,
    )


@require_http_methods(["POST", "DELETE"])
def submit_rating(request, image_id):
    """API endpoint to submit, update, or delete a rating for an image

    DELETE is kept alongside POST because it is the supported way for a user to
    clear a rating they previously left.
    """
    if not request.user.is_authenticated:
        return JsonResponse(
            {"success": False, "error": "Authentication required"}, status=401
        )

    image = get_image_or_404(editable_images_for(request.user), image_id)

    if request.method == "DELETE":
        deleted_count, _ = ImageRating.objects.filter(
            image=image, user=request.user
        ).delete()

        if deleted_count == 0:
            return JsonResponse(
                {"success": False, "error": "No rating found to delete"},
                status=404,
            )

        return JsonResponse(
            {
                "success": True,
                "message": "Rating cleared successfully",
                "user_rating": None,
                **_rating_summary(image),
            }
        )

    try:
        data = parse_json_body(request)
        rating = _validate_rating(data)
    except InvalidInput as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    try:
        with transaction.atomic():
            image_rating, _ = ImageRating.objects.update_or_create(
                image=image,
                user=request.user,
                defaults={"rating": rating},
            )
    except Exception:
        logger.exception(
            "Rating failed for image %s (user %s)", image_id, request.user.pk
        )
        return JsonResponse(
            {"success": False, "error": "Unable to save this rating."}, status=500
        )

    return JsonResponse(
        {
            "success": True,
            "message": "Rating submitted successfully",
            "rating_id": image_rating.id,
            "user_rating": rating,
            **_rating_summary(image),
        }
    )


def _rating_summary(image):
    """Current average and count for an image, as returned to rating clients."""
    ratings = image.ratings.all()
    avg_rating = ratings.aggregate(Avg("rating"))["rating__avg"]
    return {
        "avg_rating": float(avg_rating) if avg_rating else None,
        "rating_count": ratings.count(),
    }


def _validate_rating(data):
    """Read the 1-10 star rating out of a request body."""
    rating = data.get("rating")
    if rating is None:
        raise InvalidInput("Missing 'rating' field")
    if isinstance(rating, bool):
        raise InvalidInput("Rating must be an integer")

    try:
        rating = int(rating)
    except ValueError, TypeError:
        raise InvalidInput("Rating must be an integer")

    if not (1 <= rating <= 10):
        raise InvalidInput("Rating must be between 1 and 10")

    return rating


@require_http_methods(["POST"])
def skip_image(request, image_id):
    """API endpoint to skip an image"""
    # A skip is a statement about the georeferencing queue, so it uses the same
    # eligibility policy as a point submission.
    image = get_image_or_404(
        georeferenceable_images_for(request.user, aerial=False), image_id
    )

    try:
        data = parse_json_body(request)
        reason = validate_text(
            data, "reason", max_length=settings.SKIP_REASON_MAX_LENGTH
        )
    except InvalidInput as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    # Anonymous skips are not tracked; there is no stable identity to attach
    # them to, and the queue deliberately keeps showing skipped images anyway.
    if request.user.is_authenticated:
        try:
            # A repeat skip is not an error: unique_together (image, user)
            # means the first reason stands, and get_or_create already
            # resolves a concurrent insert of the same pair.
            ImageSkip.objects.get_or_create(
                image=image,
                user=request.user,
                defaults={"reason": reason},
            )
        except Exception:
            logger.exception(
                "Skip failed for image %s (user %s)", image_id, request.user.pk
            )
            return JsonResponse(
                {"success": False, "error": "Unable to record this skip."},
                status=500,
            )

    return JsonResponse({"success": True})


@require_http_methods(["POST"])
def mark_difficulty(request, image_id):
    """Mark the difficulty of an image (admin only)"""
    # Check if user is authenticated and is staff
    if not request.user.is_authenticated:
        return JsonResponse(
            {"success": False, "error": "Authentication required"}, status=401
        )

    if not request.user.is_staff:
        return JsonResponse(
            {"success": False, "error": "Admin permissions required"}, status=403
        )

    image = get_object_or_404(Image, id=image_id)
    difficulty = request.POST.get("difficulty")

    if difficulty in ["easy", "medium", "hard"]:
        image.difficulty = difficulty
        image.save(update_fields=["difficulty"])
        return JsonResponse(
            {"success": True, "message": f"Image marked as {difficulty}"}
        )
    else:
        return JsonResponse(
            {"success": False, "error": "Invalid difficulty level"}, status=400
        )


@require_http_methods(["POST"])
def mark_scale(request, image_id):
    """Mark the scale of an image (admin only)"""
    if not request.user.is_authenticated or not request.user.is_staff:
        return JsonResponse(
            {"success": False, "error": "Admin permissions required"}, status=403
        )

    image = get_object_or_404(Image, id=image_id)
    scale = request.POST.get("scale")

    if scale == "none":
        image.scale = None
        image.save(update_fields=["scale"])
        return JsonResponse({"success": True, "message": "Image scale removed"})

    try:
        scale_val = int(scale)
        if 1 <= scale_val <= 5:
            image.scale = scale_val
            image.save(update_fields=["scale"])
            return JsonResponse(
                {"success": True, "message": f"Image scale marked as {scale}"}
            )
        else:
            return JsonResponse(
                {"success": False, "error": "Invalid scale value"}, status=400
            )
    except ValueError, TypeError:
        return JsonResponse(
            {"success": False, "error": "Invalid scale value"}, status=400
        )


@require_http_methods(["POST"])
def mark_will_not_georef(request, image_id):
    """Mark an image as 'will not georeference' (admin only)"""
    # Check if user is authenticated and is staff
    if not request.user.is_authenticated:
        return JsonResponse(
            {"success": False, "error": "Authentication required"}, status=401
        )

    if not request.user.is_staff:
        return JsonResponse(
            {"success": False, "error": "Admin permissions required"}, status=403
        )

    image = get_object_or_404(Image, id=image_id)

    # Get the desired state from POST data, defaulting to True for backwards compatibility
    will_not_georef = request.POST.get("will_not_georef", "true").lower() in (
        "true",
        "1",
        "yes",
    )

    image.will_not_georef = will_not_georef
    image.save(update_fields=["will_not_georef"])
    message = (
        'Image marked as "will not georeference"'
        if will_not_georef
        else 'Removed "will not georeference" flag'
    )

    return JsonResponse({"success": True, "message": message})


@require_http_methods(["POST"])
def mark_aerial(request, image_id):
    """Toggle the aerial flag for an image (admin only)"""
    # Check if user is authenticated and is staff
    if not request.user.is_authenticated:
        return JsonResponse(
            {"success": False, "error": "Authentication required"}, status=401
        )
    if not request.user.is_staff:
        return JsonResponse(
            {"success": False, "error": "Admin permissions required"}, status=403
        )
    image = get_object_or_404(Image, id=image_id)
    # Get the desired state from POST data, defaulting to True for backwards compatibility
    aerial = request.POST.get("aerial", "true").lower() in (
        "true",
        "1",
        "yes",
    )
    image.aerial = aerial
    image.save(update_fields=["aerial"])
    message = "Image marked as aerial" if aerial else "Removed aerial marking"
    return JsonResponse({"success": True, "message": message})


def _bulk_set_image_flag(request, field):
    """
    Set a boolean flag to True on many images at once (admin only).

    Shared implementation for the bulk "mark as from above" / "mark as will not
    georeference" actions. A queryset UPDATE bypasses the post_save signal that
    keeps the denormalized stats tables in sync, so we refresh the affected
    collections here.
    """
    if not request.user.is_authenticated:
        return JsonResponse(
            {"success": False, "error": "Authentication required"}, status=401
        )
    if not request.user.is_staff:
        return JsonResponse(
            {"success": False, "error": "Admin permissions required"}, status=403
        )

    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse(
            {"success": False, "error": "Invalid JSON in request body"}, status=400
        )

    try:
        image_ids = [int(image_id) for image_id in data.get("image_ids", [])]
    except AttributeError, TypeError, ValueError:
        return JsonResponse(
            {"success": False, "error": "Invalid image IDs"}, status=400
        )

    if not image_ids:
        return JsonResponse(
            {"success": False, "error": "No images selected"}, status=400
        )

    # Only images that don't already have the flag set will actually change.
    # Filtering to those makes .update() return the true number changed
    # (total selected minus those previously tagged).
    images = Image.objects.filter(id__in=image_ids, **{field: False})
    collection_ids = list(images.values_list("collection_id", flat=True).distinct())
    updated_count = images.update(**{field: True})

    # The queryset UPDATE above skips the post_save signal, so refresh the
    # denormalized stats for the affected collections directly. Both tables
    # bucket on will_not_georef and aerial, so both need it.
    CollectionStats.refresh_for(collection_ids)
    CollectionRegionStats.refresh_for(collection_ids)

    return JsonResponse({"success": True, "updated_count": updated_count})


@require_http_methods(["POST"])
def bulk_mark_aerial(request):
    """Mark multiple images as aerial ("from above") at once (admin only)."""
    return _bulk_set_image_flag(request, "aerial")


@require_http_methods(["POST"])
def bulk_mark_will_not_georef(request):
    """Mark multiple images as "will not georeference" at once (admin only)."""
    return _bulk_set_image_flag(request, "will_not_georef")


def _parse_staff_bulk_request(request):
    """Authorize a staff-only bulk request and resolve its selected images.

    Returns ``(data, image_ids, None)`` on success, or ``(None, None,
    response)`` with the JSON error to send back. Every ID must resolve, so
    a request naming a missing image writes nothing.
    """
    if not request.user.is_authenticated:
        error = ("Authentication required", 401)
    elif not request.user.is_staff:
        error = ("Admin permissions required", 403)
    else:
        try:
            data = parse_json_body(request)
            image_ids = parse_image_ids(data.get("image_ids"))
            # .only("pk"): a bare existence check, which shouldn't haul
            # each image's embedding out of the database.
            get_images_or_404(accessible_images_for(request.user).only("pk"), image_ids)
        except (InvalidInput, ValueError) as exc:
            error = (str(exc), 400)
        except Http404:
            error = ("Some selected images could not be found", 404)
        else:
            return data, image_ids, None

    message, status = error
    return None, None, JsonResponse({"success": False, "error": message}, status=status)


def _region_json(region):
    if region is None:
        return None
    return {
        "wikidata_id": region.wikidata_item.wikidata_id,
        "short_name": region.short_name,
        "long_name": region.long_name,
    }


@require_http_methods(["POST"])
def bulk_region_preview(request):
    """Summarize the regions the selected images are in (admin only).

    Shown in the bulk "change region" modal before anything is written, so
    staff can see what they are about to overwrite. Images are split by
    where their region comes from: ``image_level`` groups images with a
    region set on the image itself (which a bulk change replaces), and
    ``inherited`` groups images whose region falls through to their
    collection or source — ``region`` is null there when neither sets one.
    Each list is ordered by descending count.
    """
    _, image_ids, error = _parse_staff_bulk_request(request)
    if error:
        return error

    rows = list(
        Image.objects.filter(pk__in=image_ids)
        .annotate(
            inherited_region_id=Coalesce(
                "collection__region_id", "collection__source__region_id"
            )
        )
        .values("region_id", "inherited_region_id")
        .annotate(count=Count("pk"))
    )

    image_level, inherited = {}, {}
    for row in rows:
        if row["region_id"] is not None:
            bucket, region_id = image_level, row["region_id"]
        else:
            bucket, region_id = inherited, row["inherited_region_id"]
        bucket[region_id] = bucket.get(region_id, 0) + row["count"]

    regions = Region.objects.select_related("wikidata_item").in_bulk(
        [rid for rid in (*image_level, *inherited) if rid is not None]
    )

    def groups(bucket):
        return [
            {"region": _region_json(regions.get(region_id)), "count": count}
            for region_id, count in sorted(
                bucket.items(), key=lambda item: item[1], reverse=True
            )
        ]

    return JsonResponse(
        {
            "success": True,
            "total": len(image_ids),
            "image_level": groups(image_level),
            "inherited": groups(inherited),
        }
    )


@require_http_methods(["POST"])
def bulk_set_region(request):
    """Set, or clear, the image-level region of many images (admin only).

    The body carries ``region``: a region's Wikidata QID, or null to clear
    the image-level region so the images fall back to their collection's or
    source's. The key is required, so a client that forgets it can't wipe
    regions by accident. ``updated_count`` counts only images whose
    image-level region actually changed.

    The queryset UPDATE skips the post_save signals, so the region-split
    stats tables are refreshed here. The sitewide CollectionStats can't move
    when only regions do, so it's left alone. Region-filtered map tiles are
    computed live and cached at the CDN by tile version, so the version is
    bumped too.
    """
    data, image_ids, error = _parse_staff_bulk_request(request)
    if error:
        return error

    if "region" not in data:
        return JsonResponse({"success": False, "error": "Missing region"}, status=400)
    qid = data["region"]
    if qid is None:
        region = None
    elif isinstance(qid, str):
        region = (
            Region.objects.select_related("wikidata_item")
            .filter(wikidata_item__wikidata_id=qid)
            .first()
        )
        if region is None:
            return JsonResponse(
                {"success": False, "error": "Unknown region"}, status=400
            )
    else:
        return JsonResponse({"success": False, "error": "Invalid region"}, status=400)

    selected = Image.objects.filter(pk__in=image_ids)
    if region is None:
        changing = selected.filter(region__isnull=False)
    else:
        # exclude() on a nullable FK keeps the NULL rows, so images that
        # inherit their region are updated too.
        changing = selected.exclude(region=region)
    collection_ids = list(changing.values_list("collection_id", flat=True).distinct())
    updated_count = changing.update(region=region)

    if updated_count:
        # The write has already committed. A failed refresh only leaves
        # stale stats or tiles until the next event or the periodic
        # reconcile, so log it rather than report the write as failed.
        for refresh in (
            lambda: CollectionRegionStats.refresh_for(collection_ids),
            lambda: CollectionContributorStats.refresh_for(collection_ids),
            TileVersion.bump,
        ):
            try:
                refresh()
            except Exception:
                logger.warning(
                    f"Bulk region change: post-write refresh failed for "
                    f"collections {collection_ids}",
                    exc_info=True,
                )

    return JsonResponse(
        {
            "success": True,
            "updated_count": updated_count,
            "region": _region_json(region),
        }
    )


def get_random_image(request):
    """Get a random image for georeferencing"""
    # Get images that haven't been georeferenced and aren't marked as will_not_georef
    # Exclude duplicate images from being suggested
    available_images = Image.objects.filter(
        georeferences__isnull=True,
        will_not_georef=False,
        duplicate_of__isnull=True,
        collection__public=True,
        collection__source__public=True,
    )

    # Note: We deliberately do NOT exclude skipped images - users should be able to
    # go back and georeference images they previously skipped

    # Filter by difficulty if specified
    difficulty = request.GET.get("difficulty")
    if difficulty in ["easy", "medium", "hard"]:
        available_images = available_images.filter(difficulty=difficulty)

    # Get a random image
    image = available_images.order_by("?").first()

    if image:
        return redirect("images:image_detail", image_id=image.id)
    else:
        messages.info(
            request,
            "No more images available for georeferencing with your current filters.",
        )
        return redirect("images:image_list")


def image_stats(request):
    """Display statistics about the georeferencing progress"""
    # Only show stats for public sources/collections
    public_images = Image.objects.filter(
        collection__public=True, collection__source__public=True
    )

    total_images = public_images.count()
    georeferenced_images = (
        public_images.filter(georeferences__isnull=False).distinct().count()
    )
    will_not_georef_images = public_images.filter(will_not_georef=True).count()
    pending_images = total_images - georeferenced_images - will_not_georef_images

    difficulty_stats = {
        "easy": public_images.filter(difficulty="easy").count(),
        "medium": public_images.filter(difficulty="medium").count(),
        "hard": public_images.filter(difficulty="hard").count(),
        "unrated": public_images.filter(difficulty__isnull=True).count(),
    }

    context = {
        "total_images": total_images,
        "georeferenced_images": georeferenced_images,
        "will_not_georef_images": will_not_georef_images,
        "pending_images": pending_images,
        "difficulty_stats": difficulty_stats,
        "completion_percentage": (georeferenced_images / total_images * 100)
        if total_images > 0
        else 0,
    }

    return render(request, "images/stats.html", context)


@require_http_methods(["POST"])
@staff_member_required
def update_image_scale(request):
    """
    API endpoint to update the scale of an image from the labeling interface.
    """
    image_id = request.POST.get("image_id")
    scale = request.POST.get("scale")

    image = get_object_or_404(Image, id=image_id)

    try:
        scale_val = int(scale)
        if 1 <= scale_val <= 5:
            image.scale = scale_val
            image.save(update_fields=["scale"])
            return JsonResponse(
                {"success": True, "message": f"Image scale marked as {scale}"}
            )
        else:
            return JsonResponse(
                {"success": False, "error": "Invalid scale value"}, status=400
            )
    except ValueError, TypeError:
        return JsonResponse(
            {"success": False, "error": "Invalid scale value"}, status=400
        )


@staff_member_required
def label_scales(request):
    """
    Admin interface for labeling the scale of images.
    Can be filtered by a search query.
    """
    georeferenced_only = (
        request.GET.get("georeferenced_only", "false").lower() == "true"
    )
    query = request.GET.get("q", "").strip()
    search_type = request.GET.get("search_type", "text")  # 'text' or 'semantic'

    # Start with images that need scale labeling
    images = Image.objects.filter(scale__isnull=True)

    if georeferenced_only:
        images = images.filter(georeferences__isnull=False).distinct()

    if query:
        if search_type == "semantic":
            try:
                query_embedding = _get_text_embedding(query)
                embedding_str = "[" + ",".join(map(str, query_embedding)) + "]"
                base_image_ids = list(images.values_list("id", flat=True))

                if not base_image_ids:
                    images = Image.objects.none()
                else:
                    with connection.cursor() as cursor:
                        # Find images with embeddings and order by similarity
                        sql = f"""
                            SELECT id, ({VECTOR_SQL} <=> {QUERY_VECTOR_SQL}) as distance
                            FROM images_image
                            WHERE id = ANY(%s) AND embedding IS NOT NULL
                            ORDER BY {VECTOR_SQL} <=> {QUERY_VECTOR_SQL}
                        """
                        cursor.execute(
                            sql, [embedding_str, base_image_ids, embedding_str]
                        )
                        result_ids = [row[0] for row in cursor.fetchall()]

                    if not result_ids:
                        images = Image.objects.none()
                    else:
                        # Preserve the search order
                        preserved_order = Case(
                            *[
                                When(pk=pk, then=pos)
                                for pos, pk in enumerate(result_ids)
                            ]
                        )
                        images = Image.objects.filter(id__in=result_ids).order_by(
                            preserved_order
                        )

            except Exception:  # Broad exception to avoid crashing the admin page
                # Could log this error
                images = images.order_by("id")  # Fallback to default ordering

        elif search_type == "text" and HAS_POSTGRES_SEARCH:
            try:
                base_image_ids = list(images.values_list("id", flat=True))
                distance_threshold = 0.7  # A reasonable default

                if not base_image_ids:
                    images = Image.objects.none()
                else:
                    with connection.cursor() as cursor:
                        sql = """
                            SELECT id, LEAST(
                                COALESCE(%(query)s <<-> title, 1.0),
                                COALESCE(%(query)s <<-> description, 1.0)
                            ) as distance
                            FROM images_image
                            WHERE id = ANY(%(ids)s)
                            AND LEAST(
                                COALESCE(%(query)s <<-> title, 1.0),
                                COALESCE(%(query)s <<-> description, 1.0)
                            ) < %(threshold)s
                            ORDER BY distance ASC
                        """
                        params = {
                            "query": query,
                            "ids": base_image_ids,
                            "threshold": distance_threshold,
                        }
                        cursor.execute(sql, params)
                        result_ids = [row[0] for row in cursor.fetchall()]

                    if not result_ids:
                        images = Image.objects.none()
                    else:
                        preserved_order = Case(
                            *[
                                When(pk=pk, then=pos)
                                for pos, pk in enumerate(result_ids)
                            ]
                        )
                        images = Image.objects.filter(id__in=result_ids).order_by(
                            preserved_order
                        )
            except Exception:
                images = images.order_by("id")
        else:
            # If search is requested but not possible, just order by ID
            images = images.order_by("id")
    else:
        # No query, default ordering
        images = images.order_by("id")

    image_data = []
    for image in images:
        image_data.append(
            {
                "id": image.id,
                "title": image.title,
                "permalink": image.display_permalink,
                "description": image.description,
                "date_display": image.date_display,
                "scale": image.scale,
                "absolute_url": image.get_absolute_url(),
            }
        )

    context = {
        "title": "Label Image Scales",
        "images": images,
        "image_data_json": json.dumps(image_data),
        "site_title": "Georef Admin",
        "site_header": "Image Georeferencing Admin",
        "georeferenced_only": georeferenced_only,
        "search_query": query,
        "search_type": search_type,
    }

    return render(request, "admin/images/label_scales.html", context)
