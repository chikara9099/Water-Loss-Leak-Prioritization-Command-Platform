# Command line replay, for demos and checks without the UI.
#   python -m app.api.replay reset
#   python -m app.api.replay seed
#   python -m app.api.replay b c
import json
import sys

from app.api import db
from app.api import seed
from app.api import scenarios
from app.api import records


def main(args):
    db.init()
    if not args:
        print("usage: python -m app.api.replay [reset] [seed] [status] [a b c d e h]")
        return
    for word in args:
        if word == "reset":
            seed.reset()
            print("reset done")
        elif word == "seed":
            res = seed.seed()
            print(json.dumps(res, indent=2))
        elif word == "samples":
            res = seed.seed(use_extended=False)
            print(json.dumps(res, indent=2))
        elif word == "status":
            with db.get_engine().connect() as conn:
                print(json.dumps(records.system_summary(conn), indent=2))
        else:
            res = scenarios.apply(word)
            print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
