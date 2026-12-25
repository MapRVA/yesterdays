import json
import re

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from directories.models import Directory, Entry, EntryComment, Page

PAYLOAD = "</script><script>window.pwned = 1</script>"


class EntryCommentXssTests(TestCase):
    """Comment text is user-supplied and must not break out of the page's
    inline <script> (it used to be embedded with json.dumps + |safe)."""

    @classmethod
    def setUpTestData(cls):
        directory = Directory.objects.create(title="1900 Directory", slug="1900")
        page = Page.objects.create(directory=directory)
        cls.entry = Entry.objects.create(
            page=page, original_text="Smith John, clerk", x=1, y=1, w=10, h=10
        )
        cls.user = User.objects.create_user(username="osm_1", first_name="Mallory")

    def _get_entry_page(self):
        return self.client.get(
            reverse(
                "directories:entry_validate_specific",
                kwargs={"entry_uuid": self.entry.uuid},
            )
        )

    def test_comment_cannot_close_script_block(self):
        EntryComment.objects.create(entry=self.entry, user=self.user, text=PAYLOAD)

        html = self._get_entry_page().content.decode()

        self.assertNotIn(PAYLOAD, html)
        self.assertNotIn("<script>window.pwned", html)

    def test_comment_round_trips_through_json_script(self):
        EntryComment.objects.create(entry=self.entry, user=self.user, text=PAYLOAD)

        html = self._get_entry_page().content.decode()

        match = re.search(
            r'<script id="entry-timeline" type="application/json">(.*?)</script>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        timeline = json.loads(match.group(1))
        self.assertEqual(
            [event["text"] for event in timeline if event["type"] == "comment"],
            [PAYLOAD],
        )

    def test_comment_posted_through_api_is_escaped(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse(
                "directories:add_entry_comment",
                kwargs={"entry_uuid": self.entry.uuid},
            ),
            data=json.dumps({"text": PAYLOAD}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)

        html = self._get_entry_page().content.decode()

        self.assertNotIn(PAYLOAD, html)
