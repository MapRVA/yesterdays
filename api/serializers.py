import ipaddress
import json
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError as DjangoValidationError
from edtf import parse_edtf
from edtf.parser.edtf_exceptions import EDTFParseException
from oauth2_provider.settings import oauth2_settings
from oauth2_provider.validators import AllowedURIValidator
from rest_framework import serializers
from rest_framework.validators import UniqueValidator
from rest_framework_gis.serializers import GeoFeatureModelSerializer


def _is_loopback_host(host):
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


from images.models import (
    AerialGeoreference,
    AerialGeoreferenceValidation,
    Collection,
    Comment,
    Georeference,
    GeoreferenceValidation,
    Image,
    License,
    PreCollection,
    Source,
)
from regions.models import Region
from subjects.models import OsmElement, Subject, WikidataItem
from subjects.sparql_safety import looks_like_qid

# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------


def _get_osm_id(user):
    if user.username.startswith("osm_"):
        return int(user.username[4:])
    return 0


class UserSerializer(serializers.ModelSerializer):
    id = serializers.SerializerMethodField()
    username = serializers.CharField(source="get_display_name", read_only=True)
    point_georeferences = serializers.IntegerField(read_only=True)
    from_above_georeferences = serializers.IntegerField(read_only=True)

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "point_georeferences",
            "from_above_georeferences",
        ]

    def get_id(self, obj):
        return _get_osm_id(obj)


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


class SourceSerializer(serializers.ModelSerializer):
    collections_url = serializers.SerializerMethodField()
    collection_count = serializers.IntegerField(read_only=True)
    image_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Source
        fields = [
            "id",
            "name",
            "slug",
            "url",
            "description",
            "public",
            "collection_count",
            "image_count",
            "collections_url",
        ]

    def get_collections_url(self, obj):
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(f"/api/v2/sources/{obj.id}/collections/")
        return None


class SourceSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Source
        fields = ["id", "name", "slug"]


# ---------------------------------------------------------------------------
# Collections
# ---------------------------------------------------------------------------


class CollectionSerializer(serializers.ModelSerializer):
    source = SourceSummarySerializer(read_only=True)
    image_count = serializers.IntegerField(read_only=True)
    images_url = serializers.SerializerMethodField()

    class Meta:
        model = Collection
        fields = [
            "id",
            "name",
            "slug",
            "url",
            "description",
            "source",
            "public",
            "image_count",
            "images_url",
        ]

    def get_images_url(self, obj):
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(f"/api/v2/images/?collection={obj.id}")
        return None


class CollectionSummarySerializer(serializers.ModelSerializer):
    source_name = serializers.CharField(source="source.name", read_only=True)

    class Meta:
        model = Collection
        fields = ["id", "name", "slug", "source_name"]


# ---------------------------------------------------------------------------
# Licenses, Wikidata, Subjects
# ---------------------------------------------------------------------------


class LicenseSerializer(serializers.ModelSerializer):
    class Meta:
        model = License
        fields = ["name", "display_name", "permalink"]


class WikidataItemSerializer(serializers.ModelSerializer):
    uri = serializers.SerializerMethodField()

    class Meta:
        model = WikidataItem
        fields = ["wikidata_id", "uri", "title", "description"]

    def get_uri(self, obj):
        return f"https://www.wikidata.org/entity/{obj.wikidata_id}"


class SubjectSummarySerializer(serializers.ModelSerializer):
    wikidata = WikidataItemSerializer(source="wikidata_item", read_only=True)

    class Meta:
        model = Subject
        fields = ["id", "title", "slug", "wikidata"]


class SubjectSerializer(serializers.ModelSerializer):
    wikidata = WikidataItemSerializer(source="wikidata_item", read_only=True)
    description = serializers.SerializerMethodField()
    image_count = serializers.IntegerField(read_only=True)
    images_url = serializers.SerializerMethodField()

    class Meta:
        model = Subject
        fields = [
            "id",
            "title",
            "slug",
            "description",
            "wikidata",
            "image_count",
            "images_url",
        ]

    def get_description(self, obj):
        return obj.get_description()

    def get_images_url(self, obj):
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(f"/api/v2/images/?subject={obj.id}")
        return None


class OsmElementGeoSerializer(GeoFeatureModelSerializer):
    """OSM geometry for a subject as a GeoJSON Feature."""

    # None until the element's type has been recorded; see OsmElement.osm_type.
    osm_ref = serializers.CharField(read_only=True, allow_null=True)

    class Meta:
        model = OsmElement
        geo_field = "geometry"
        fields = ["osm_id", "osm_type", "osm_ref"]


# ---------------------------------------------------------------------------
# Validations
# ---------------------------------------------------------------------------


class ValidationSerializer(serializers.ModelSerializer):
    validated_by = serializers.CharField(
        source="validated_by.get_display_name", read_only=True
    )

    class Meta:
        model = GeoreferenceValidation
        fields = ["validation", "validated_by", "notes", "validated_at"]


class FromAboveValidationSerializer(serializers.ModelSerializer):
    validated_by = serializers.CharField(
        source="validated_by.get_display_name", read_only=True
    )

    class Meta:
        model = AerialGeoreferenceValidation
        fields = ["validation", "validated_by", "notes", "validated_at"]


# ---------------------------------------------------------------------------
# Comments — nested in image detail
# ---------------------------------------------------------------------------


class CommentSerializer(serializers.ModelSerializer):
    commented_by = serializers.CharField(
        source="commented_by.get_display_name", read_only=True
    )

    class Meta:
        model = Comment
        fields = ["id", "text", "commented_by", "created_at"]


# ---------------------------------------------------------------------------
# Georeferences (point) — nested in image detail
# ---------------------------------------------------------------------------


class GeoreferenceInlineSerializer(serializers.ModelSerializer):
    """Point georeference as shown within an image detail response."""

    georeferenced_by = serializers.CharField(
        source="georeferenced_by.get_display_name",
        default="Anonymous",
        read_only=True,
    )
    latitude = serializers.FloatField(source="point.y", read_only=True)
    longitude = serializers.FloatField(source="point.x", read_only=True)
    validations = ValidationSerializer(many=True, read_only=True)

    class Meta:
        model = Georeference
        fields = [
            "id",
            "latitude",
            "longitude",
            "direction",
            "confidence",
            "confidence_notes",
            "georeferenced_by",
            "georeferenced_at",
            "validations",
        ]


# ---------------------------------------------------------------------------
# From-above georeferences (polygon) — nested in image detail
# ---------------------------------------------------------------------------


class FromAboveGeoreferenceInlineSerializer(serializers.ModelSerializer):
    """From-above (polygon) georeference as shown within an image detail response."""

    georeferenced_by = serializers.CharField(
        source="georeferenced_by.get_display_name",
        default="Anonymous",
        read_only=True,
    )
    polygon = serializers.SerializerMethodField()
    validations = FromAboveValidationSerializer(many=True, read_only=True)

    class Meta:
        model = AerialGeoreference
        fields = [
            "id",
            "polygon",
            "confidence",
            "confidence_notes",
            "georeferenced_by",
            "georeferenced_at",
            "validations",
        ]

    def get_polygon(self, obj):
        """Return polygon as GeoJSON geometry dict."""
        return json.loads(obj.polygon.geojson)


# ---------------------------------------------------------------------------
# Georeferences — standalone GeoJSON endpoints
# ---------------------------------------------------------------------------


class GeoreferenceGeoSerializer(GeoFeatureModelSerializer):
    """Point georeference as a GeoJSON Feature (for /api/v2/georeferences/)."""

    image_id = serializers.IntegerField(source="image.id", read_only=True)
    image_title = serializers.CharField(source="image.title", read_only=True)
    image_thumbnail = serializers.URLField(source="image.thumbnail", read_only=True)
    georeferenced_by = serializers.CharField(
        source="georeferenced_by.get_display_name",
        default="Anonymous",
        read_only=True,
    )
    validation_count = serializers.IntegerField(
        source="_validation_count",
        default=0,
        read_only=True,
    )

    class Meta:
        model = Georeference
        geo_field = "point"
        fields = [
            "id",
            "image_id",
            "image_title",
            "image_thumbnail",
            "direction",
            "confidence",
            "georeferenced_by",
            "georeferenced_at",
            "validation_count",
        ]


class FromAboveGeoreferenceGeoSerializer(GeoFeatureModelSerializer):
    """From-above georeference as a GeoJSON Feature (for /api/v2/from-above-georeferences/)."""

    image_id = serializers.IntegerField(source="image.id", read_only=True)
    image_title = serializers.CharField(source="image.title", read_only=True)
    image_thumbnail = serializers.URLField(source="image.thumbnail", read_only=True)
    georeferenced_by = serializers.CharField(
        source="georeferenced_by.get_display_name",
        default="Anonymous",
        read_only=True,
    )
    validation_count = serializers.IntegerField(
        source="_validation_count",
        default=0,
        read_only=True,
    )

    class Meta:
        model = AerialGeoreference
        geo_field = "polygon"
        fields = [
            "id",
            "image_id",
            "image_title",
            "image_thumbnail",
            "confidence",
            "georeferenced_by",
            "georeferenced_at",
            "validation_count",
        ]


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

_GEOREF_STATUS_LABELS = {
    "pending": "available",
}


def _get_georeference_status(image):
    # Prefer the annotated value (set on list views) to avoid N+1 queries.
    # Falls back to the model property for detail views with prefetched data.
    status = getattr(image, "_georeference_status", None) or image.georeference_status
    return _GEOREF_STATUS_LABELS.get(status, status)


class ImageSerializer(serializers.ModelSerializer):
    collection = CollectionSummarySerializer(read_only=True)
    license = LicenseSerializer(read_only=True)
    subjects = SubjectSummarySerializer(many=True, read_only=True)
    from_above = serializers.BooleanField(source="aerial", read_only=True)
    duplicate_of = serializers.IntegerField(source="duplicate_of_id", read_only=True)
    permalink = serializers.CharField(source="display_permalink", read_only=True)
    rotation = serializers.SerializerMethodField()
    mirror = serializers.SerializerMethodField()
    georeference_status = serializers.SerializerMethodField()
    date_display = serializers.CharField(read_only=True)
    georeferences = GeoreferenceInlineSerializer(many=True, read_only=True)
    from_above_georeferences = FromAboveGeoreferenceInlineSerializer(
        source="aerial_georeferences", many=True, read_only=True
    )
    comments = CommentSerializer(many=True, read_only=True)
    detail_url = serializers.SerializerMethodField()

    class Meta:
        model = Image
        fields = [
            "id",
            "title",
            "permalink",
            "thumbnail",
            "original_url",
            "description",
            "creator",
            "license",
            "original_date",
            "edtf_date",
            "date_display",
            "collection",
            "subjects",
            "from_above",
            "duplicate_of",
            "scale",
            "mirror",
            "rotation",
            "georeference_status",
            "georeferences",
            "from_above_georeferences",
            "comments",
            "detail_url",
            "iiif_url",
        ]

    def get_rotation(self, obj):
        if obj.has_transform and not obj.transformed_permalink:
            return 0
        return obj.rotation

    def get_mirror(self, obj):
        if obj.has_transform and not obj.transformed_permalink:
            return "none"
        return obj.mirror

    def get_georeference_status(self, obj):
        return _get_georeference_status(obj)

    def get_detail_url(self, obj):
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(f"/api/v2/images/{obj.id}/")
        return None


class ImageListSerializer(serializers.ModelSerializer):
    """Lighter serializer for list views — omits nested subjects and description."""

    collection = CollectionSummarySerializer(read_only=True)
    from_above = serializers.BooleanField(source="aerial", read_only=True)
    duplicate_of = serializers.IntegerField(source="duplicate_of_id", read_only=True)
    date_display = serializers.CharField(read_only=True)
    georeference_status = serializers.SerializerMethodField()
    detail_url = serializers.SerializerMethodField()

    class Meta:
        model = Image
        fields = [
            "id",
            "title",
            "thumbnail",
            "creator",
            "original_date",
            "date_display",
            "from_above",
            "duplicate_of",
            "collection",
            "georeference_status",
            "detail_url",
        ]

    def get_georeference_status(self, obj):
        return _get_georeference_status(obj)

    def get_detail_url(self, obj):
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(f"/api/v2/images/{obj.id}/")
        return None


# ---------------------------------------------------------------------------
# Write serializers (import workstation)
# ---------------------------------------------------------------------------


class SourceCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Source
        fields = ["id", "name", "slug", "url", "description", "public"]
        read_only_fields = ["id"]
        extra_kwargs = {
            "public": {"required": False, "default": False},
        }


class CollectionCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Collection
        fields = ["id", "name", "slug", "source", "url", "description", "public"]
        read_only_fields = ["id"]
        extra_kwargs = {
            "url": {"required": False, "default": ""},
            "description": {"required": False, "default": ""},
            "public": {"required": False, "default": False},
        }


class SubjectRelatedField(serializers.SlugRelatedField):
    """Resolve a subject from its Wikidata Q-ID or, failing that, its slug.

    Slugs are not unique, so one that matches several subjects is rejected
    rather than guessed at.
    """

    default_error_messages = {
        "ambiguous": (
            "More than one subject has the slug {value}; use its Wikidata Q-ID instead."
        ),
    }

    def to_internal_value(self, data):
        if looks_like_qid(data):
            try:
                return self.get_queryset().get(wikidata_item__wikidata_id=data)
            except Subject.DoesNotExist:
                self.fail("does_not_exist", slug_name="wikidata_id", value=data)
        try:
            return super().to_internal_value(data)
        except Subject.MultipleObjectsReturned:
            self.fail("ambiguous", value=data)


class RegionRelatedField(serializers.SlugRelatedField):
    """Resolve a region from its Wikidata Q-ID or its unique slug.

    Blank strings are treated as omitted (None) so import payloads can pass
    ``""`` or ``null`` interchangeably.
    """

    def to_internal_value(self, data):
        if data == "":
            return None
        if looks_like_qid(data):
            try:
                return self.get_queryset().get(wikidata_item__wikidata_id=data)
            except Region.DoesNotExist:
                self.fail("does_not_exist", slug_name="wikidata_id", value=data)
        return super().to_internal_value(data)


class ImportMetadataSerializer(serializers.Serializer):
    """Image metadata supplied when committing an uploaded file."""

    title = serializers.CharField(max_length=500)
    original_date = serializers.CharField(max_length=50)
    edtf_date = serializers.CharField(max_length=50)
    source_url = serializers.URLField(required=False, allow_blank=True, default="")
    description = serializers.CharField(required=False, allow_blank=True, default="")
    creator = serializers.CharField(
        required=False, allow_blank=True, max_length=100, default=""
    )
    reference_id = serializers.CharField(
        required=False, allow_blank=True, max_length=100, default=""
    )
    license_name = serializers.CharField(
        required=False, allow_blank=True, max_length=500, default=""
    )
    rotation = serializers.ChoiceField(
        choices=[0, 90, 180, 270], required=False, default=0
    )
    mirror = serializers.ChoiceField(
        choices=["none", "h", "v"], required=False, default="none"
    )
    subjects = SubjectRelatedField(
        many=True,
        slug_field="slug",
        queryset=Subject.objects.all(),
        required=False,
        default=list,
    )
    region = RegionRelatedField(
        slug_field="slug",
        queryset=Region.objects.all(),
        required=False,
        allow_null=True,
        default=None,
    )

    def validate_edtf_date(self, value):
        try:
            parsed = parse_edtf(value)
        except EDTFParseException:
            raise serializers.ValidationError(f"Invalid EDTF date: {value}")
        if isinstance(parsed.lower_strict(), float) or isinstance(
            parsed.upper_strict(), float
        ):
            raise serializers.ValidationError(
                f'EDTF date "{value}" is open-ended; both a start and end '
                "date are required."
            )
        return value

    def validate_license_name(self, value):
        if not value:
            return value
        if not License.objects.filter(name__iexact=value).exists():
            raise serializers.ValidationError(f"License '{value}' is not recognized.")
        return value


class ImportCommitSerializer(ImportMetadataSerializer):
    slot_id = serializers.UUIDField()


class ImportCancelSerializer(serializers.Serializer):
    slot_ids = serializers.ListField(
        child=serializers.UUIDField(), min_length=1, max_length=100
    )


class ImageReplaceSerializer(serializers.Serializer):
    slot_id = serializers.UUIDField()


PRE_COLLECTION_EXISTS = (
    "This collection already has a pre-collection; stage images into that one."
)


class PreCollectionSerializer(serializers.ModelSerializer):
    """A staged-import review queue and how many of its images are in each state."""

    counts = serializers.SerializerMethodField()
    review_url = serializers.SerializerMethodField()

    class Meta:
        model = PreCollection
        fields = [
            "id",
            "name",
            "description",
            "target_collection",
            "created_at",
            "counts",
            "review_url",
        ]
        read_only_fields = ["id", "created_at"]
        extra_kwargs = {
            "description": {"required": False, "default": ""},
            "target_collection": {
                "validators": [
                    UniqueValidator(
                        queryset=PreCollection.objects.all(),
                        message=PRE_COLLECTION_EXISTS,
                    )
                ]
            },
        }

    def get_review_url(self, obj):
        url = obj.get_absolute_url()
        request = self.context.get("request")
        return request.build_absolute_uri(url) if request else url

    def get_counts(self, obj):
        return {
            "uploading": getattr(obj, "uploading_count", 0),
            "awaiting_review": getattr(obj, "awaiting_review_count", 0),
            "reserved": getattr(obj, "reserved_count", 0),
            "queued_for_import": getattr(obj, "queued_count", 0),
            "errors": getattr(obj, "error_count", 0),
        }


class StagedUploadItemSerializer(serializers.Serializer):
    content_type = serializers.CharField(
        max_length=100, required=False, default="image/jpeg"
    )
    # Optional: lets a previously rejected image be skipped before upload.
    reference_id = serializers.CharField(
        required=False, allow_blank=True, max_length=100, default=""
    )
    source_url = serializers.URLField(required=False, allow_blank=True, default="")


class StagedUploadSerializer(serializers.Serializer):
    items = StagedUploadItemSerializer(many=True, allow_empty=False)

    def validate_items(self, value):
        limit = settings.PRECOLLECTION_UPLOAD_MAX_SLOTS
        if len(value) > limit:
            raise serializers.ValidationError(f"At most {limit} items per request.")
        return value


class StagedCommitItemSerializer(ImportMetadataSerializer):
    pre_image_uuid = serializers.UUIDField()


class StagedCommitSerializer(serializers.Serializer):
    items = serializers.ListField(child=serializers.DictField(), allow_empty=False)

    def validate_items(self, value):
        limit = settings.PRECOLLECTION_UPLOAD_MAX_SLOTS
        if len(value) > limit:
            raise serializers.ValidationError(f"At most {limit} items per request.")
        return value


class StagedCancelSerializer(serializers.Serializer):
    pre_image_uuids = serializers.ListField(
        child=serializers.UUIDField(), min_length=1, max_length=500
    )


class StagedRenewSerializer(serializers.Serializer):
    pre_image_uuids = serializers.ListField(child=serializers.UUIDField(), min_length=1)

    def validate_pre_image_uuids(self, value):
        limit = settings.PRECOLLECTION_UPLOAD_MAX_SLOTS
        if len(value) > limit:
            raise serializers.ValidationError(
                f"At most {limit} slots can be renewed per request."
            )
        return value


class AppRegistrationSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=255)
    redirect_uris = serializers.CharField(
        help_text="Space-separated list of redirect URIs."
    )
    client_type = serializers.ChoiceField(
        choices=[("public", "public"), ("confidential", "confidential")],
    )

    def validate_redirect_uris(self, value):
        uris = value.strip().split()
        if not uris:
            raise serializers.ValidationError("At least one redirect URI is required.")

        allowed_schemes = {
            s.lower() for s in oauth2_settings.ALLOWED_REDIRECT_URI_SCHEMES
        }
        validator = AllowedURIValidator(
            allowed_schemes,
            name="redirect uri",
            allow_path=True,
            allow_query=True,
            allow_hostname_wildcard=oauth2_settings.ALLOW_URI_WILDCARDS,
        )

        errors = []
        for uri in uris:
            try:
                validator(uri)
            except DjangoValidationError as e:
                msg = e.messages[0] if e.messages else "invalid URI"
                errors.append(f"{uri}: {msg}")
                continue

            parts = urlsplit(uri)
            if parts.scheme == "http" and not _is_loopback_host(parts.hostname):
                errors.append(
                    f"{uri}: http:// is only allowed for loopback addresses "
                    f"(127.0.0.0/8, ::1, or localhost); use https:// otherwise"
                )
        if errors:
            raise serializers.ValidationError(errors)

        return " ".join(uris)
