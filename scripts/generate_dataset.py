"""Generate the synthetic contract dataset into data/.

Usage: python scripts/generate_dataset.py [--seed 20261121] [--families 48] [--out data]
"""
import argparse
from pathlib import Path

from contract_billing.generation.dataset import build_dataset


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=20261121)
    ap.add_argument("--families", type=int, default=48)
    ap.add_argument("--out", type=Path, default=Path("data"))
    a = ap.parse_args()
    stats = build_dataset(a.out, seed=a.seed, n_families=a.families)
    for k, v in stats.items():
        print(f"{k:>16}: {v}")


if __name__ == "__main__":
    main()
