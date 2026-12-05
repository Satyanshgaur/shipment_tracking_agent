"""python -m diagnosis XS1013     full diagnosis JSON
python -m diagnosis --all      one-line summary per shipment"""

import sys

from . import Store, diagnose_all


def main(argv: list[str]) -> None:
    store = Store.load()
    diags = diagnose_all(store)
    if not argv or argv[0] == "--all":
        print(f"NOW = {store.rules.now:%a %d %b %Y %H:%M} UTC\n")
        print(f"{'ref':7} {'stage':17} {'status':10} {'pace':20} {'bottleneck':22} {'stale':16} {'P(late)':>7}  scenario")
        for ref, d in diags.items():
            stage = d.current_stage.code if d.current_stage else "-"
            p = "-" if d.prob_late_lognormal is None else f"{d.prob_late_lognormal:.2f}"
            print(f"{ref:7} {stage:17} {d.status:10} {d.pace:20} {d.bottleneck.kind:22} {d.stale.kind:16} {p:>7}  "
                  f"{store.shipments[ref]['scenario'][:60]}")
        return
    print(diags[argv[0].upper()].model_dump_json(indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
