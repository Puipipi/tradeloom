"""Store synthetic order steps with their actual database foreign keys."""


def copy_order_steps(order, rows, actor):
    saved = {}
    for row in rows:
        details = row.details.copy()
        if row.kind == "offer":
            details["design_id"] = saved[details["design_id"]].pk
        elif row.kind == "cost":
            details["offer"] = str(saved[int(details["offer"])].pk)
        elif row.kind == "report":
            plan = saved[int(details["plan"])]
            if plan.kind != "plan":
                raise ValueError("A production report must reference a plan")
            details["plan"] = str(plan.pk)
        elif row.kind == "quality" and "rework_from" in details:
            original = details["rework_from"]
            details["rework_from"] = saved[original].pk
            details["result"] = details["result"].replace(f"#{original}", f"#{saved[original].pk}")
        saved[row.pk] = order.steps.create(actor=actor, kind=row.kind, details=details)
