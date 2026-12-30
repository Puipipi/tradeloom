"""Local English review is an optional, non-submitting part of customer outreach."""
from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.utils.html import escape

from enterprise_portal.customer_drafts import UpdateDraftForm


class CustomerOutreachReviewTests(SimpleTestCase):
    def render_logs(self, locale="en", *, allowed=True, paused=False, archived=False, preview=True):
        form = UpdateDraftForm(None, initial={"locale": locale})
        return render_to_string("workbench/enterprise_customer_logs.html", {
            "customer": {"id": "synthetic"},
            "crm_profile": {"archived": archived},
            "followup_paused": paused,
            "update_form": form if allowed else None,
            "update_preview": {"subject": "Sample", "body": self.body} if preview else None,
        })

    body = "Hello,\n\nFOB </textarea><script>untrusted()</script>\n\nNo further updates."

    def test_review_respects_outreach_visibility(self):
        for restricted in ({"allowed": False}, {"paused": True}, {"archived": True}):
            html = self.render_logs(**restricted)
            self.assertNotIn("data-outreach-review", html)
            self.assertNotIn("customer-outreach-review.js", html)

    def test_review_uses_an_escaped_copy_only_for_the_english_preview(self):
        for options in ({}, {"locale": "es"}, {"locale": "zh"}, {"locale": "fr"}, {"preview": False}):
            html = self.render_logs(**options)
            self.assertIn("data-outreach-review", html)
            self.assertEqual(html.count("customer-outreach-review.js"), 1)
            before, review = html.split("data-outreach-review", 1)
            self.assertEqual(before.count("<form"), before.count("</form>"))
            self.assertNotIn("<script>untrusted()", html)
            if options.get("preview", True):
                self.assertIn(f'readonly>{escape(self.body)}</textarea>', before)
            panel = review.split("</details>", 1)[0]
            self.assertNotIn("<form", panel)
            self.assertNotIn("name=", panel)
            self.assertIn('type="button"', panel)
            self.assertNotIn('type="submit"', panel)
            self.assertIn('autocomplete="off"', panel)
            self.assertIn('spellcheck="false"', panel)
            self.assertIn("data-review-text", panel)
            self.assertIn("data-review-check", panel)
            self.assertIn("data-review-note", panel)
            self.assertIn("data-review-results", panel)
            self.assertEqual(str(escape(self.body)) in panel, not options)
