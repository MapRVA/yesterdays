from django.contrib.syndication.views import Feed
from django.db.models import Max, Q
from django.shortcuts import get_object_or_404
from django.utils.feedgenerator import Rss201rev2Feed

from images.models import Image
from subjects.models import Subject

MAX_ITEMS = 50


class SubjectActivityFeed(Feed):
    """Subject-specific RSS feed showing searchable images tagged with a subject."""

    feed_type = Rss201rev2Feed
    item_guid_is_permalink = False

    def get_object(self, request, qid):
        return get_object_or_404(
            Subject.objects.select_related("wikidata_item"),
            wikidata_item__wikidata_id=qid,
        )

    def title(self, subject):
        return f"Yesterdays – {subject.title}"

    def link(self, subject):
        return subject.get_absolute_url()

    def description(self, subject):
        return f"Latest images tagged with {subject.title} on Yesterdays."

    def items(self, subject):
        relevant_subject_ids = list(
            Subject.objects.filter(
                Q(pk=subject.pk) | Q(ancestors__ancestor=subject.wikidata_item)
            )
            .values_list("pk", flat=True)
            .distinct()
        )
        return (
            Image.objects.filter(
                subject_mappings__subject_id__in=relevant_subject_ids,
                is_searchable=True,
            )
            .annotate(
                tagged_at=Max(
                    "subject_mappings__created_at",
                    filter=Q(subject_mappings__subject_id__in=relevant_subject_ids),
                )
            )
            .order_by("-tagged_at", "-id")[:MAX_ITEMS]
        )

    def item_title(self, image):
        return image.title or f"Image #{image.id}"

    def item_description(self, image):
        return image.description or ""

    def item_link(self, image):
        return image.get_absolute_url()

    def item_pubdate(self, image):
        return getattr(image, "tagged_at", None) or image.created_at

    def item_guid(self, image):
        return f"yesterdays:subject-image:{image.pk}"
