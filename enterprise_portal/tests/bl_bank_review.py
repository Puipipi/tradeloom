"""Exercise the actual assignment and independent bank-review forms on synthetic orders."""
from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient


def verify_order_receipts(case, order):
    reviewer = get_user_model().objects.create_user(username=f"verify-{order.pk.hex}")
    assign = reverse("enterprise-trade-operations") + f"?order={order.pk}&tab=assign"
    before = order.revision
    granted = case.client.post(assign, dict(csrfmiddlewaretoken=case.csrf, revision=before,
                                            member=reviewer.username, duty="reconcile", method="分配"))
    case.assertEqual(granted.status_code, 302)
    order.refresh_from_db()
    case.assertEqual(order.revision, before + 1)

    staff = EmailVerifiedClient(enforce_csrf_checks=True)
    staff.force_login(reviewer)
    work = reverse("enterprise-trade-tasks") + f"?order={order.pk}&tab=reconcile"
    case.assertEqual(staff.get(work).status_code, 200)
    payments = list(order.steps.filter(kind="payment", details__direction__in=["客户到账", "客户退款"]))
    case.assertTrue(payments)
    for payment in payments:
        case.assertNotEqual(payment.actor_id, reviewer.pk)
        before = order.revision
        saved = staff.post(work, dict(
            csrfmiddlewaretoken=staff.cookies["csrftoken"].value, revision=before, action="finance_review",
            payment_id=payment.pk, decision="verify", checked_amount=payment.details["amount"],
            reason="模拟银行凭据与本单流水逐笔核对", confirmed="on",
        ))
        case.assertEqual(saved.status_code, 302)
        order.refresh_from_db()
        case.assertEqual(order.revision, before + 1)
        record = order.steps.last()
        case.assertEqual((record.kind, record.actor_id, record.details["payment_id"], record.details["decision"]),
                         ("finance_review", reviewer.pk, payment.pk, "verify"))
