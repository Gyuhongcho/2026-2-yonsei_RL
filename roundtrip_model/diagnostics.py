"""Reproduce the Q-update ablation and audit the beam's initial pruning."""
import argparse
import json
from pathlib import Path
from random import Random

from .__main__ import STAGE, describe, load, load_network, positive
from .evaluation import PassengerData
from .search import beam_priority, monte_carlo


def beam_start_rank(env, route, seed):
    outbound, inbound = [[stop["id"] for stop in leg["stops"]] for leg in route["directions"]]
    target = (outbound[0], inbound[-1]), (outbound[-1], inbound[0])
    rng = Random(seed)
    # All initial states have no completed route segment and therefore zero partial benefit.
    ordered = sorted(env.starts, key=lambda state: (beam_priority(env, state, 0.), rng.random()), reverse=True)
    return next(rank for rank, state in enumerate(ordered, 1) if (state.site, state.outer) == target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("comparison", type=Path, help="JSON produced by python -m roundtrip_model")
    parser.add_argument("--episodes", type=positive, default=3000)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    comparison = json.loads(args.comparison.read_text(encoding="utf-8"))
    config = comparison["config"]
    rl = comparison["method_results"]["rl"]
    beam = comparison["method_results"]["beam"]
    epsilon = rl["selected_setting"]
    env = load_network(config)
    data = PassengerData(STAGE, load, env.roads, config, comparison["smoke_days"])
    train = data.evaluator("train")
    validation = data.evaluator("validation")
    test = data.evaluator("test")

    audit = []
    results = []
    for original in rl["final"]:
        seed = original["seed"]
        if original["test"] is not None:
            rank = beam_start_rank(env, original["route"], seed)
            audit.append({"seed": seed, "rank": rank, "total_starts": len(env.starts),
                          "retained": rank <= beam["selected_setting"]})
        budget, stats = monte_carlo(env, train, comparison["budget"], args.episodes, epsilon, seed, learn=False)
        state = budget.best[1] if budget.best else None
        results.append({
            "seed": seed, **stats,
            "completed_evaluations": budget.used,
            "best_score_by_evaluation": budget.trace,
            "train": budget.best[0] if state else None,
            "validation": validation.score(state) if state else None,
            "test": test.score(state) if state else None,
            "route": describe(state, env.roads) if state else None,
        })
        print(f"seed {seed}: {budget.used} completed evaluations, "
              f"test score {results[-1]['test']['score'] if state else 'no complete route'}", flush=True)
    output = {
        "epsilon": epsilon,
        "completed_route_budget": comparison["budget"],
        "episode_limit": args.episodes,
        "smoke_days": comparison["smoke_days"],
        "beam_initial_ranks": audit,
        "results": results,
    }
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
