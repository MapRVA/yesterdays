from django.contrib.syndication.views import Feed
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.feedgenerator import Rss201rev2Feed

from activity.views import DEFAULT_EVENT_TYPES, get_activity_events
from regions.models import Region
from subjects.sparql_safety import looks_like_qid

MAX_ITEMS = 50


def _resolve_region_or_404(region_key):
    """Resolve a region from a Wikidata Q-ID, ``QID-slug``, or Region slug."""
    qs = Region.objects.select_related("wikidata_item")
    if looks_like_qid(region_key):
        return get_object_or_404(qs, wikidata_item__wikidata_id=region_key)
    prefix = region_key.split("-", 1)[0]
    if looks_like_qid(prefix):
        return get_object_or_404(qs, wikidata_item__wikidata_id=prefix)
    return get_object_or_404(qs, slug=region_key)


def _display_name(user):
    return user.get_display_name() if hasattr(user, "get_display_name") else user.username


def _member_image_summary(members, total_count, max_titles=5):
    titles = [
        member.image.title or "Untitled"
        for member in members[:max_titles]
        if member.image is not None
    ]
    if not titles:
        return ""
    summary = ", ".join(titles)
    if total_count > len(titles):
        summary += f", and {total_count - len(titles)} more"
    return summary


class SitewideActivityFeed(Feed):
    """RSS feed mirroring the activity feed, sitewide or scoped to a Region."""

    feed_type = Rss201rev2Feed
    item_guid_is_permalink = False

    def get_object(self, request, region_key=None):
        if region_key is None:
            return None
        return _resolve_region_or_404(region_key)

    def title(self, region):
        if region is not None:
            return f"Yesterdays – Activity in {region.long_name}"
        return "Yesterdays – Activity Feed"

    def link(self, region):
        base = reverse("activity:feed")
        if region is not None:
            return f"{base}?region={region.wikidata_item.wikidata_id}"
        return base

    def description(self, region):
        if region is not None:
            return f"Recent georeferences, comments, subjects, collections, and milestones in {region.long_name} on Yesterdays."
        return "Recent georeferences, comments, subjects, collections, and milestones on Yesterdays."

    def items(self, region):
        return get_activity_events(
            limit=MAX_ITEMS,
            event_types=DEFAULT_EVENT_TYPES,
            region=region,
        )

    def item_title(self, item):
        event_type, event, _timestamp = item
        if event_type == "group":
            count = getattr(event, "feed_count", event.count)
            noun = "an image" if count == 1 else f"{count} images"
            if event.user:
                return f"{_display_name(event.user)} georeferenced {noun}"
            actor = "An anonymous user" if count == 1 else "Anonymous user(s)"
            return f"{actor} georeferenced {noun}"
        if event_type == "comment":
            image_title = event.image.title or "an image"
            return f"{_display_name(event.commented_by)} commented on {image_title}"
        if event_type == "milestone":
            return f"{_display_name(event.user)} reached {event.count} georeferences!"
        if event_type == "sitewide":
            return f"Yesterdays reached {event.count} images georeferenced!"
        if event_type == "validation":
            image_title = event.image.title or "an image"
            return (
                f"{_display_name(event.validated_by)} marked a georeference as "
                f"{event.validation} on {image_title}"
            )
        if event_type == "subject":
            actor = _display_name(event.user)
            count = getattr(event, "feed_count", event.count)
            members = getattr(event, "feed_members", [])
            subject_title = event.subject.title if event.subject else "a deleted subject"
            if event.action == "added":
                if count == 1 and members and members[0].image:
                    return f"{actor} added subject {subject_title} to {members[0].image.title or 'an image'}"
                return f"{actor} added subject {subject_title} to {count} images"
            if event.action == "removed":
                if count == 1 and members and members[0].image:
                    return f"{actor} removed subject {subject_title} from {members[0].image.title or 'an image'}"
                return f"{actor} removed subject {subject_title} from {count} images"
            image_title = (
                members[0].image.title or "an image"
                if members and members[0].image
                else "an image"
            )
            return f"{actor} reordered subjects on {image_title}"
        if event_type == "new_subject":
            if event.user:
                return f"{_display_name(event.user)} introduced a new subject: {event.subject.title}"
            return f"New subject: {event.subject.title}"
        if event_type == "new_collection":
            return f"New collection: {event.collection.name}"
        return str(event)

    def item_description(self, item):
        event_type, event, _timestamp = item
        if event_type == "group":
            count = getattr(event, "feed_count", event.count)
            members = getattr(event, "feed_members", [])
            summary = _member_image_summary(members, count)
            if summary:
                return f"Georeferenced: {summary}."
            noun = "1 image was" if count == 1 else f"{count} images were"
            return f"{noun} georeferenced."
        if event_type == "comment":
            return event.text
        if event_type == "milestone":
            return (
                f"{_display_name(event.user)} reached a milestone of "
                f"{event.count} georeferenced images."
            )
        if event_type == "sitewide":
            return f"The community has georeferenced {event.count} historical images."
        if event_type == "validation":
            return event.notes or f"Georeference marked as {event.validation}."
        if event_type == "subject":
            count = getattr(event, "feed_count", event.count)
            members = getattr(event, "feed_members", [])
            summary = _member_image_summary(members, count)
            return summary or str(event)
        if event_type == "new_subject":
            return (
                event.subject.wikidata_item.description
                or f"New subject introduced: {event.subject.title}."
            )
        if event_type == "new_collection":
            return (
                event.collection.description
                or f"{event.collection.name} ({event.collection.source.name}) was added to Yesterdays."
            )
        return str(event)

    def item_link(self, item):
        event_type, event, _timestamp = item
        if event_type == "group":
            count = getattr(event, "feed_count", event.count)
            members = getattr(event, "feed_members", [])
            if count == 1 and members and members[0].image is not None:
                return members[0].image.get_absolute_url()
            return reverse("activity:feed")
        if event_type == "comment":
            return event.image.get_absolute_url()
        if event_type == "milestone":
            return reverse("user_profile", kwargs={"username": _display_name(event.user)})
        if event_type == "sitewide":
            return reverse("activity:feed")
        if event_type == "validation":
            return event.image.get_absolute_url()
        if event_type == "subject":
            count = getattr(event, "feed_count", event.count)
            members = getattr(event, "feed_members", [])
            if count == 1 and members and members[0].image is not None:
                return members[0].image.get_absolute_url()
            if event.subject is not None:
                return event.subject.get_absolute_url()
            return reverse("activity:feed")
        if event_type == "new_subject":
            return event.subject.get_absolute_url()
        if event_type == "new_collection":
            return event.collection.get_absolute_url()
        return reverse("activity:feed")

    def item_pubdate(self, item):
        return item[2]

    def item_guid(self, item):
        event_type, event, _timestamp = item
        if event_type == "validation":
            return f"yesterdays:activity:validation:{event.__class__.__name__.lower()}:{event.pk}"
        return f"yesterdays:activity:{event_type}:{event.pk}"
