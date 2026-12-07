"""On-device proof that an INT8 trajectory snapshot preserves acceleration."""

import os

from latent_engine import Int8AssociativeLatentEngine
from latent_snapshot import freeze, thaw


BASE_PATH = "trajectory_snapshot_probe"


def run():
    for suffix in (".0", ".1"):
        try:
            os.remove(BASE_PATH + suffix)
        except OSError:
            pass
    try:
        source = Int8AssociativeLatentEngine(state_alpha=0.5,
                                              trajectory_gate=True)
        source.observe(27.0, 55.0)
        source.observe(28.2, 55.0)
        frozen = freeze(source, BASE_PATH)
        restored = Int8AssociativeLatentEngine(state_alpha=0.5,
                                                trajectory_gate=True)
        thawed = thaw(restored, BASE_PATH)
        next_source = source.observe(29.4, 55.0)
        next_restored = restored.observe(29.4, 55.0)
        return {"snapshot_bytes": frozen["bytes"],
                "generation": thawed["generation"],
                "source_acceleration_temperature": next_source[
                    "acceleration_temperature"],
                "restored_acceleration_temperature": next_restored[
                    "acceleration_temperature"],
                "trajectory_continuous": (
                    next_source["acceleration_temperature"] ==
                    next_restored["acceleration_temperature"])}
    finally:
        for suffix in (".0", ".1"):
            try:
                os.remove(BASE_PATH + suffix)
            except OSError:
                pass


if __name__ == "__main__":
    print(run())
