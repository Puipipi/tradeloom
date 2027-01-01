"""Keep signed source quantities and prices independent of settlement projections."""
from .trade_logic import state as native_state


def state(order):
    from .bridge_effective import gross
    with gross():
        return native_state(order)
