"""Run the pinned OpenHands CLI with its native Laminar decorators enabled."""
import sys

import lmnr


def main():
    # openhands-sdk supplies this false default to lmnr 0.7.64, which
    # predates the keyword. Preserve all native span creation and capture.
    observe = lmnr.observe

    def compatible_observe(*, rollout_entrypoint=False, **kwargs):
        if rollout_entrypoint:
            raise ValueError("The pinned Laminar version does not support rollout entrypoints")
        return observe(**kwargs)

    lmnr.observe = compatible_observe
    from openhands_cli.entrypoint import main as cli

    return cli()


if __name__ == "__main__":
    sys.exit(main())
