from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase

from workbench.customers import native_analysis as native


class NativeCustomerAnalysisTests(SimpleTestCase):
    customer = "b" * 32
    source = "c" * 32
    session = "tl-customer-" + "d" * 32
    bridge_key = "0" * 64

    def setUp(self):
        self.factory = RequestFactory()
        self.enterContext(patch.dict("os.environ", {"TRADELOOM_NATIVE_BRIDGE_KEY": self.bridge_key}))

    def call(self, action, data, key=None):
        request = self.factory.post("/api/customer-analysis/native/" + action, data,
                                    content_type="application/json",
                                    HTTP_X_TRADELOOM_NATIVE_BRIDGE=key or self.bridge_key)
        return native.native_analysis(request, action)

    def assignment(self):
        import json
        context = {"source_id": self.source, "line_count": 2, "orders": [], "contacts": []}
        with patch.object(native.profile, "analysis_context", return_value=context) as lookup:
            response = self.call("bind", {"session_id": self.session, "customer_id": self.customer,
                                          "source_id": self.source})
        lookup.assert_called_once_with(self.customer, self.source)
        self.assertEqual(response.status_code, 200)
        return {"session_id": self.session, "grant": json.loads(response.content)["grant"]}

    def test_grant_requires_native_key_and_matches_only_its_session(self):
        assignment = self.assignment()
        payload = {**assignment, "start": 1, "end": 2}
        with patch.object(native.profile, "excerpt", return_value=[]) as read:
            self.assertEqual(self.call("excerpt", payload, key="1" * 64).status_code, 403)
            self.assertEqual(self.call("excerpt", {**payload, "grant": "forged"}).status_code, 403)
            self.assertEqual(self.call("excerpt", {**payload, "session_id": "tl-customer-" + "e" * 32}).status_code, 403)
            self.assertEqual(self.call("excerpt", {**payload, "source_id": "f" * 32}).status_code, 422)
            read.assert_not_called()
            self.assertEqual(self.call("excerpt", payload).status_code, 200)
            read.assert_called_once_with(self.customer, self.source, 1, 2)

    def test_native_proposals_cannot_cite_other_sources_or_approve(self):
        assignment = self.assignment()
        with patch.object(native.profile, "propose", return_value={"id": "result", "status": "pending"}) as propose:
            for observation, status in [
                ({"citations": [{"source_id": self.source}, {"source_id": "a" * 32}]}, 403),
                ({"citations": [{}], "status": "verified"}, 422),
            ]:
                self.assertEqual(self.call("propose", {**assignment, "observation": observation}).status_code, status)
            propose.assert_not_called()
            observation = {"citations": [{"source_id": self.source, "start": 1, "end": 1}]}
            self.assertEqual(self.call("propose", {**assignment, "observation": observation}).status_code, 200)
            propose.assert_called_once_with(self.customer, self.source, observation)
