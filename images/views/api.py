import hashlib
import json

from django.conf import settings
from django.contrib.gis.geos import Point
from django.db import connection
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse

from regions.models import Region

from ..models import Image, TileVersion
from .core import get_min_scale_for_zoom


def geojson_endpoint(request):
    """Return GeoJSON FeatureCollection of georeferenced images.

    Reads from the public_georeferences_mvt materialized view for performance,
    joining to live tables only for permalink and subject data.
    """

    # Apply filters based on GET parameters
    image_id = request.GET.get("image")
    collection_id = request.GET.get("collection")
    source_id = request.GET.get("source")
    subject_id = request.GET.get("subject")

    where_conditions = []
    where_params = []

    if image_id:
        where_conditions.append("mv.image_id = %s")
        where_params.append(image_id)
    if collection_id:
        where_conditions.append("i.collection_id = %s")
        where_params.append(collection_id)
    if source_id:
        where_conditions.append(
            "i.collection_id IN (SELECT id FROM images_collection WHERE source_id = %s)"
        )
        where_params.append(source_id)
    if subject_id:
        where_conditions.append(
            "mv.image_id IN (SELECT image_id FROM images_subjectmapping WHERE subject_id = %s)"
        )
        where_params.append(subject_id)

    where_clause = " AND ".join(where_conditions)
    if where_clause:
        where_clause = f"WHERE {where_clause}"

    sql = f"""
        SELECT
            mv.image_id,
            ST_X(mv.point) as lon,
            ST_Y(mv.point) as lat,
            COALESCE(i.transformed_permalink, i.permalink) as permalink,
            mv.original_date,
            mv.edtf_date,
            mv.start_decdate,
            mv.fuzzy_start_decdate,
            mv.end_decdate,
            mv.fuzzy_end_decdate,
            mv.scale,
            mv.direction,
            (
                SELECT array_agg(wi.wikidata_id)
                FROM images_subjectmapping sm
                JOIN subjects_subject ss ON sm.subject_id = ss.id
                JOIN subjects_wikidataitem wi ON ss.wikidata_item_id = wi.id
                WHERE sm.image_id = mv.image_id
            ) as subjects
        FROM public_georeferences_mvt mv
        JOIN images_image i ON mv.image_id = i.id
        {where_clause}
    """

    features = []
    with connection.cursor() as cursor:
        cursor.execute(sql, where_params)
        columns = [col.name for col in cursor.description]

        for row in cursor.fetchall():
            data = dict(zip(columns, row))

            img_entry = request.build_absolute_uri(
                reverse("images:image_detail", kwargs={"image_id": data["image_id"]})
            )

            properties = {
                "img_url": data["permalink"],
                "img_entry": img_entry,
                "original_date": data["original_date"] or None,
                "edtf_date": data["edtf_date"] or None,
                "start_decdate": data["start_decdate"],
                "fuzzy_start_decdate": data["fuzzy_start_decdate"],
                "end_decdate": data["end_decdate"],
                "fuzzy_end_decdate": data["fuzzy_end_decdate"],
            }

            if data["direction"] is not None:
                properties["direction"] = data["direction"]

            if data["scale"] and data["scale"] != 0:
                properties["scale"] = data["scale"]

            if data["subjects"]:
                properties["subjects"] = data["subjects"]

            features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [data["lon"], data["lat"]],
                    },
                    "properties": properties,
                }
            )

    geojson = {"type": "FeatureCollection", "features": features}

    return JsonResponse(geojson)


def _build_aerial_georeference_feature(image, aerial_georeference, request):
    """
    Helper function to build a GeoJSON feature for an aerial georeference.

    Args:
        image: Image model instance
        aerial_georeference: AerialGeoreference model instance
        request: Django request object (for building absolute URLs)

    Returns:
        GeoJSON feature dict
    """
    # Build the image entry URL (absolute URL to image detail page)
    img_entry = request.build_absolute_uri(
        reverse("images:image_detail", kwargs={"image_id": image.id})
    )

    # Build properties
    properties = {
        "id": image.id,
        "img_url": image.display_permalink,
        "img_entry": img_entry,
        "original_date": str(image.original_date) if image.original_date else None,
        "edtf_date": str(image.edtf_date) if image.edtf_date else None,
        "start_decdate": image.start_decdate,
        "fuzzy_start_decdate": image.fuzzy_start_decdate,
        "end_decdate": image.end_decdate,
        "fuzzy_end_decdate": image.fuzzy_end_decdate,
        "confidence": aerial_georeference.confidence,
        "georeferenced_by": aerial_georeference.georeferenced_by.username
        if aerial_georeference.georeferenced_by
        else None,
    }

    # Only include scale if it's not None
    if image.scale is not None:
        properties["scale"] = image.scale

    # Add subjects as Wikidata IDs if they exist
    subject_wikidata_ids = [
        mapping.subject.wikidata_item.wikidata_id
        for mapping in image.subject_mappings.all()
        if mapping.subject.wikidata_item
    ]
    if subject_wikidata_ids:
        properties["subjects"] = subject_wikidata_ids

    return {
        "type": "Feature",
        "geometry": json.loads(aerial_georeference.polygon.geojson),
        "properties": properties,
    }


def aerial_geojson_endpoint(request):
    """Return GeoJSON FeatureCollection of aerial georeferences (most recent per image)"""
    # Start with all aerial images that have aerial georeferences from public collections/sources
    images = (
        Image.objects.select_related("collection__source")
        .prefetch_related("aerial_georeferences")
        .filter(
            aerial=True,  # Must be marked as aerial
            aerial_georeferences__isnull=False,  # Must have aerial georeferences
            collection__public=True,  # Collection must be public
            collection__source__public=True,  # Source must be public
            duplicate_of__isnull=True,  # Exclude duplicate images
        )
        .distinct()
    )

    # Apply filters based on GET parameters
    image_id = request.GET.get("image")
    collection_id = request.GET.get("collection")
    source_id = request.GET.get("source")
    subject_id = request.GET.get("subject")

    if image_id:
        images = images.filter(id=image_id)
    if collection_id:
        images = images.filter(collection_id=collection_id)
    if source_id:
        images = images.filter(collection__source_id=source_id)
    if subject_id:
        images = images.filter(subject_mappings__subject_id=subject_id)

    # Build GeoJSON features
    features = []
    for image in images:
        # Get the most recent aerial georeference (like get_georeference for regular ones)
        aerial_georeference = image.get_aerial_georeference()
        if not aerial_georeference:  # Skip if no aerial georeference found
            continue

        feature = _build_aerial_georeference_feature(
            image, aerial_georeference, request
        )
        features.append(feature)

    # Build final GeoJSON
    geojson = {"type": "FeatureCollection", "features": features}
    return JsonResponse(geojson)


def polygonal_georeferences_at_point(request):
    """
    API endpoint that returns all aerial georeferences that overlap a given point.

    Query parameters:
    - lat: Latitude (required)
    - lon: Longitude (required)

    Returns: GeoJSON FeatureCollection of aerial georeferences containing the point
    """

    # Get lat/lon from query parameters
    try:
        lat = float(request.GET.get("lat"))
        lon = float(request.GET.get("lon"))
    except TypeError, ValueError:
        return JsonResponse(
            {"error": "Invalid or missing lat/lon parameters"}, status=400
        )

    # Validate coordinates are within reasonable bounds
    if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return JsonResponse({"error": "Coordinates out of valid range"}, status=400)

    # Create a Point from the coordinates (note: Point uses lon, lat order)
    point = Point(lon, lat)

    # Query for aerial georeferences that contain this point
    # We need to use the polygon field's contains lookup

    # Get all aerial images with public collections/sources

    images = (
        Image.objects.filter(
            aerial=True,  # Must be marked as aerial
            aerial_georeferences__isnull=False,  # Must have aerial georeferences
            collection__public=True,  # Collection must be public
            collection__source__public=True,  # Source must be public
            duplicate_of__isnull=True,  # Exclude duplicate images
        )
        .select_related("collection__source")
        .prefetch_related("aerial_georeferences")
        .distinct()
    )

    # Build GeoJSON features - only include if most recent georeference contains the point
    features = []
    for image in images:
        # Get the most recent aerial georeference for this image
        aerial_georeference = image.get_aerial_georeference()
        if not aerial_georeference:
            continue

        # Check if this georeference's polygon contains the point
        try:
            if not aerial_georeference.polygon.contains(point):
                continue
        except Exception:
            continue

        # Build feature using helper
        feature = _build_aerial_georeference_feature(
            image, aerial_georeference, request
        )
        # Add validation count (specific to this endpoint)
        feature["properties"]["validation_count"] = aerial_georeference.validation_count
        features.append(feature)

    # Build final GeoJSON
    geojson = {
        "type": "FeatureCollection",
        "features": features,
        "query": {
            "lat": lat,
            "lon": lon,
        },
        "count": len(features),
    }
    return JsonResponse(geojson)


def get_tile_version() -> str:
    """Get current tile data version from the database."""
    return str(TileVersion.get_version())


def bump_tile_version():
    """Increment tile version, invalidating all cached tiles."""
    return str(TileVersion.bump())


def _image_point_filters(request):
    """The image filters shared by the image_points tiles and their bounds.

    Returns the keyword arguments for ``_image_point_conditions`` and whether
    any filter is set.
    """
    region_qid = request.GET.get("region")
    filters = {
        "image_id": request.GET.get("image"),
        "collection_id": request.GET.get("collection"),
        "source_id": request.GET.get("source"),
        "subject_id": request.GET.get("subject"),
        "album_id": request.GET.get("album"),
        "georeferenced_by": request.GET.get("georeferenced_by"),
        "region": (
            get_object_or_404(Region, wikidata_item__wikidata_id=region_qid)
            if region_qid
            else None
        ),
    }
    return filters, any(filters.values())


def vector_tiles_endpoint(request, z, x, y, v=None):
    """Return MVT vector tiles of georeferenced images.

    Tiles are cached at the CDN edge, not on the server. Versioned URLs (v) are
    the invalidation mechanism: when the version changes, all tile URLs change,
    so stale cached tiles are simply never requested again. Unversioned URLs
    can never be invalidated, so they must not be edge-cached.
    """

    # Collect filter parameters
    enable_scale_filter = (
        request.GET.get("enable_scale_filter", "false").lower() == "true"
    )
    # Clients that need each image (ids, directions) at every zoom opt out of
    # low-zoom clustering. Not a filter: the tile still holds every image.
    points = request.GET.get("points", "").lower() in ("1", "true")
    filters, is_filtered = _image_point_filters(request)

    mvt_data = _generate_tile(
        z, x, y, enable_scale_filter, points=points, **filters
    )

    return _make_tile_response(mvt_data, is_filtered, versioned=v is not None)


def vector_tiles_bounds_endpoint(request, v):
    """Return the exact bounds of the images the image_points tiles hold for
    the same filters, as ``{"bbox": [west, south, east, north]}`` (null when
    there are none).

    Maps that zoom to their contents fit to this rather than to the features
    of their first tiles: those are snapped to the tile grid, which at the
    whole-world zoom is ~10 km, enough to miss a tight cluster entirely.
    Cached like the tiles; it lives under the same tile version.
    """
    filters, is_filtered = _image_point_filters(request)
    where_conditions, where_params = _image_point_conditions(**filters)
    where_sql = " AND ".join(where_conditions) or "TRUE"

    # Web Mercator maps each axis monotonically to longitude/latitude, so the
    # transformed extent is the extent of the transformed points.
    sql = f"""
        SELECT ST_XMin(e), ST_YMin(e), ST_XMax(e), ST_YMax(e) FROM (
            SELECT ST_Transform(
                ST_SetSRID(ST_Extent(point_3857)::geometry, 3857), 4326
            ) AS e
            FROM public_georeferences_mvt
            WHERE {where_sql}
        ) extent
        WHERE e IS NOT NULL
    """
    with connection.cursor() as cursor:
        cursor.execute(sql, where_params)
        row = cursor.fetchone()

    response = JsonResponse({"bbox": list(row) if row else None})
    if is_filtered:
        response["Cache-Control"] = "public, max-age=0, s-maxage=300"
    else:
        response["Cache-Control"] = "public, max-age=86400, s-maxage=604800"
    return response


def _make_tile_response(
    mvt_data: bytes, is_filtered: bool, versioned: bool
) -> HttpResponse:
    """Create response with appropriate cache headers."""
    response = HttpResponse(mvt_data, content_type="application/x-protobuf")

    if is_filtered:
        # Don't cache filtered tiles in browser, short edge cache
        response["Cache-Control"] = "public, max-age=0, s-maxage=300"
    elif versioned:
        # Versioned URLs mean stale tiles are never requested again, so cache aggressively
        response["Cache-Control"] = "public, max-age=86400, s-maxage=604800"
    else:
        # Unversioned URLs never rotate, so an edge-cached tile would stay stale
        # until its TTL expired, with no way to invalidate it
        response["Cache-Control"] = "public, max-age=0, s-maxage=0"

    response["ETag"] = f'"{hashlib.md5(mvt_data).hexdigest()}"'

    return response


# Image-point tile columns: filtering (id, fuzzy dates), scale visibility, and
# direction icons need the base set at every zoom; the detail set is for popups.
_TILE_BASE_COLUMNS = (
    "image_id AS id",
    "fuzzy_start_decdate",
    "fuzzy_end_decdate",
    "scale",
    "direction",
)
_TILE_DETAIL_COLUMNS = (
    "thumbnail",
    "original_date",
    "edtf_date",
    "start_decdate",
    "end_decdate",
    "confidence",
)


def _image_point_conditions(
    image_id=None,
    collection_id=None,
    source_id=None,
    subject_id=None,
    album_id=None,
    georeferenced_by=None,
    region=None,
):
    """WHERE conditions (and their params) selecting the images in
    public_georeferences_mvt that match the given filters."""
    where_conditions = []
    where_params = []

    if image_id:
        where_conditions.append("image_id = %s")
        where_params.append(image_id)
    if collection_id:
        where_conditions.append(
            "image_id IN (SELECT id FROM images_image WHERE collection_id = %s)"
        )
        where_params.append(collection_id)
    if source_id:
        where_conditions.append(
            "image_id IN (SELECT i.id FROM images_image i JOIN images_collection c ON i.collection_id = c.id WHERE c.source_id = %s)"
        )
        where_params.append(source_id)
    if region is not None:
        effective_region_sql = Image.EFFECTIVE_REGION_SQL.format(alias="i.")
        where_conditions.append(
            "image_id IN (SELECT i.id FROM images_image i "
            "WHERE i.duplicate_of_id IS NULL AND "
            + effective_region_sql
            + " = ANY(%s))"
        )
        where_params.append(region.self_and_descendant_ids())
    if subject_id:
        # Include images mapped to this subject OR to any descendant subject
        # (one whose materialized ancestor set in subjects_subjectancestor
        # contains this subject's WikidataItem).
        where_conditions.append(
            """image_id IN (
                SELECT image_id FROM images_subjectmapping
                WHERE subject_id = %s
                   OR subject_id IN (
                       SELECT sa.subject_id
                       FROM subjects_subjectancestor sa
                       JOIN subjects_subject s ON s.id = %s
                       WHERE sa.ancestor_id = s.wikidata_item_id
                   )
            )"""
        )
        where_params.append(subject_id)
        where_params.append(subject_id)
    if album_id:
        where_conditions.append(
            "image_id IN (SELECT image_id FROM images_albumimage WHERE album_id = %s)"
        )
        where_params.append(album_id)
    if georeferenced_by:
        # Matches on georeference_id, not image_id: the materialized view keeps
        # only the latest georeference per image, so this is "images whose
        # current georeference is this user's". Images they georeferenced but
        # someone else has since corrected are deliberately not their pins.
        where_conditions.append(
            "georeference_id IN (SELECT id FROM images_georeference WHERE georeferenced_by_id = %s)"
        )
        where_params.append(georeferenced_by)

    return where_conditions, where_params


def _generate_tile(
    z,
    x,
    y,
    enable_scale_filter,
    image_id=None,
    collection_id=None,
    source_id=None,
    subject_id=None,
    album_id=None,
    georeferenced_by=None,
    region=None,
    points=False,
) -> bytes:
    """Generate MVT tile from database.

    Up to MAP_TILE_CLUSTER_MAX_ZOOM (unless ``points``), images that land on
    the same tile-grid cell with the same fuzzy dates become one feature with
    a count ``n``. The client only ever sees the snapped cell, the heatmap
    sums weight × n, and the date filter keeps or drops whole clusters, so the
    map renders exactly as it would from the individual images.
    """

    # Build WHERE conditions for filtering
    where_conditions = []
    where_params = []

    if enable_scale_filter:
        min_scale = get_min_scale_for_zoom(z)
        if min_scale is not None:
            where_conditions.append("(scale >= %s OR scale = 0)")
            where_params.append(min_scale)

    conditions, params = _image_point_conditions(
        image_id=image_id,
        collection_id=collection_id,
        source_id=source_id,
        subject_id=subject_id,
        album_id=album_id,
        georeferenced_by=georeferenced_by,
        region=region,
    )
    where_conditions += conditions
    where_params += params

    where_conditions.append("ST_Intersects(point_3857, envelope)")

    if not points and z <= settings.MAP_TILE_CLUSTER_MAX_ZOOM:
        # Half-open tile bounds: a point on an edge shared by two tiles belongs
        # to exactly one of them, so clusters never need deduplicating.
        where_conditions.append(
            "ST_X(point_3857) >= ST_XMin(envelope)"
            " AND ST_X(point_3857) < ST_XMax(envelope)"
            " AND ST_Y(point_3857) > ST_YMin(envelope)"
            " AND ST_Y(point_3857) <= ST_YMax(envelope)"
        )
        sql = f"""
            SELECT ST_AsMVT(clusters.*, 'image_points') AS mvt FROM (
                SELECT
                    ST_Point(cell_x, cell_y) AS geom,
                    fuzzy_start_decdate,
                    fuzzy_end_decdate,
                    count(*) AS n
                FROM (
                    SELECT
                        ST_X(geom) AS cell_x,
                        ST_Y(geom) AS cell_y,
                        fuzzy_start_decdate,
                        fuzzy_end_decdate
                    FROM (
                        SELECT
                            ST_AsMVTGeom(point_3857, envelope) AS geom,
                            fuzzy_start_decdate,
                            fuzzy_end_decdate
                        FROM public_georeferences_mvt,
                            ST_TileEnvelope(%s, %s, %s) AS envelope
                        WHERE {" AND ".join(where_conditions)}
                    ) snapped
                    WHERE geom IS NOT NULL
                ) cells
                GROUP BY cell_x, cell_y, fuzzy_start_decdate, fuzzy_end_decdate
            ) clusters
        """
    else:
        # Low zooms hold the most points per tile, so they get only the
        # columns the client filters and styles on; popups fetch the rest on
        # demand.
        columns = _TILE_BASE_COLUMNS
        if z >= settings.MAP_TILE_DETAIL_MIN_ZOOM:
            columns += _TILE_DETAIL_COLUMNS
        sql = f"""
            SELECT ST_AsMVT(mvtgeoms.*, 'image_points') AS mvt FROM (
                SELECT
                    ST_AsMVTGeom(point_3857, envelope) AS geom,
                    {", ".join(columns)}
                FROM public_georeferences_mvt,
                    ST_TileEnvelope(%s, %s, %s) AS envelope
                WHERE {" AND ".join(where_conditions)}
            ) mvtgeoms
        """

    query_params = [z, x, y] + where_params

    with connection.cursor() as cursor:
        cursor.execute(sql, query_params)
        result = cursor.fetchone()

        if result and result[0]:
            return bytes(result[0])
        else:
            return b""


def _osm_tile_response(mvt_data: bytes) -> HttpResponse:
    """OSM element tiles change whenever the refresh rotation runs, so browsers
    always revalidate and only the edge holds them, briefly."""
    response = HttpResponse(mvt_data, content_type="application/x-protobuf")
    response["Cache-Control"] = (
        f"public, max-age=0, s-maxage={settings.SUBJECT_MAP_TILE_CACHE_SECONDS}"
    )
    response["ETag"] = f'"{hashlib.md5(mvt_data).hexdigest()}"'
    return response


def osm_elements_vector_tiles_endpoint(request, z, x, y):
    """Return MVT vector tiles of OSM elements (mixed geometries: points, lines, polygons)"""

    # Subject outlines aren't legible this far out, and elements now span the
    # globe, so a low-zoom tile would transform every geometry in the table.
    if z < settings.SUBJECT_MAP_MIN_ZOOM:
        return _osm_tile_response(b"")

    sql = """
        SELECT ST_AsMVT(mvtgeoms.*, 'osm_elements') as mvt FROM (
            SELECT
                ST_AsMVTGeom(ST_Transform(oe.geometry, 3857), ST_TileEnvelope(%s, %s, %s)) AS geom,
                oe.osm_id as osm_id,
                oe.osm_type as osm_type,
                ST_GeometryType(oe.geometry) as geom_type,
                s.title as subject_name,
                -- Mirrors Subject.url_key: the Q-ID, then "-<slug>" if any.
                w.wikidata_id || COALESCE('-' || NULLIF(s.slug, ''), '') as subject_key,
                COALESCE(
                    string_agg(CAST(sm.image_id AS text), ','),
                    ''
                ) as image_ids,
                oe.geometry_area as geometry_area
            FROM subjects_osmelement oe
            LEFT JOIN subjects_subject s ON s.id = oe.subject_id
            INNER JOIN subjects_wikidataitem w ON w.id = s.wikidata_item_id
            INNER JOIN images_subjectmapping sm ON s.id = sm.subject_id
            WHERE ST_Intersects(oe.geometry, ST_Transform(ST_TileEnvelope(%s, %s, %s), 4326))
                -- Generic subjects ("fire station") match OSM elements anywhere.
                AND NOT s.generic
            GROUP BY oe.id, s.id, oe.osm_id, oe.osm_type, oe.geometry, s.title, s.slug, w.wikidata_id, oe.geometry_area
            ORDER BY
                CASE
                    WHEN ST_GeometryType(oe.geometry) IN ('ST_Polygon', 'ST_MultiPolygon') THEN oe.geometry_area
                    ELSE 0
                END ASC,
                oe.osm_id ASC
        ) mvtgeoms
    """

    query_params = [z, x, y, z, x, y]

    with connection.cursor() as cursor:
        cursor.execute(sql, query_params)
        result = cursor.fetchone()

    return _osm_tile_response(bytes(result[0]) if result and result[0] else b"")
