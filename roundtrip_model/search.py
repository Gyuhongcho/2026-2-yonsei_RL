"""Common round-trip environment, constrained beam search and Monte Carlo control."""
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from functools import lru_cache
from heapq import nlargest
from itertools import product
from math import hypot
from random import Random
from time import perf_counter


@dataclass(frozen=True)
class Leg:
    stops: tuple
    paths: tuple
    meters: float
    minutes: float
    covers: frozenset
    arrival: tuple


@dataclass(frozen=True)
class State:
    site: tuple
    outer: tuple
    legs: tuple
    turns: tuple


class Environment:
    def __init__(self, roads, anchor_ids, config):
        self.roads, self.config = roads, config
        self.required = frozenset(anchor_ids)
        self.incoming = defaultdict(set)
        for stop in roads.stops.values():
            candidates = roads.paths(stop.id, (stop.edge, None), config["spacing_max_m"])
            for dest, paths in candidates.items():
                if any(path.meters >= config["spacing_min_m"] for path in paths):
                    self.incoming[dest].add(stop.id)
        nearby, outer = self.terminals()
        if not nearby or not outer:
            raise ValueError("No eligible site or outer terminal pairs")
        self.starts = tuple(
            State(site, end, (self.begin(site[0]),), ())
            for site, end in product(nearby, outer)
            if self.can_finish(self.begin(site[0]), end[0])
            and self.can_finish(self.begin(end[1]), site[1])
        )
        if not self.starts:
            raise ValueError("No terminal pair can serve all required access points")
        fixed_pair = config.get("fixed_terminal_pair")
        if fixed_pair is not None:
            pair_ids = tuple(fixed_pair)
            self.starts = tuple(state for state in self.starts if (*state.site, *state.outer) == pair_ids)
            if not self.starts:
                raise ValueError("Fixed terminal pair is not an eligible start in the common network")

    def begin(self, key, arrival=None):
        stop = self.roads.stops[key]
        return Leg((key,), (), 0., self.config["dwell_min"], stop.covers,
                   arrival or (stop.edge, None))

    def terminals(self):
        stops = list(self.roads.stops.values())
        site, outer = [], []
        radius = self.config["terminal_pair_radius_m"]
        for arrival in stops:
            u, v, *_ = self.roads.edges[arrival.edge]
            for departure in stops:
                if arrival.id == departure.id or hypot(*(a - b for a, b in zip(arrival.xy, departure.xy))) > radius:
                    continue
                x, y, *_ = self.roads.edges[departure.edge]
                du = tuple(b - a for a, b in zip(self.roads.xy[u], self.roads.xy[v]))
                dx = tuple(b - a for a, b in zip(self.roads.xy[x], self.roads.xy[y]))
                if sum(a * b for a, b in zip(du, dx)) >= -.5 * hypot(*du) * hypot(*dx):
                    continue
                if not self.roads.paths(arrival.id, (arrival.edge, None),
                                        self.config["turnaround_m"]).get(departure.id):
                    continue
                if arrival.covers or departure.covers:
                    site.append((departure.id, arrival.id))
                else:
                    outer.append((arrival.id, departure.id))
        return site, outer

    @lru_cache(maxsize=None)
    def remaining_steps(self, target):
        first = (target, self.roads.stops[target].covers)
        queue, result = deque([first]), {first: 0}
        while queue:
            node, covers = queue.popleft()
            for prev in self.incoming[node]:
                state = prev, covers | self.roads.stops[prev].covers
                if state not in result:
                    result[state] = result[node, covers] + 1
                    queue.append(state)
        by_stop = defaultdict(list)
        for (stop, covers), hops in result.items():
            by_stop[stop].append((covers, hops))
        return by_stop

    def steps(self, leg, target):
        remaining = self.remaining_steps(target)
        return min((hops for covers, hops in remaining.get(leg.stops[-1], ())
                    if covers | leg.covers == self.required),
                   default=self.config["stop_limit"])

    def can_finish(self, leg, target):
        return self.steps(leg, target) + len(leg.stops) <= self.config["stop_limit"]

    def preference(self, state):
        leg = state.legs[-1]
        target = state.outer[0] if len(state.legs) == 1 else state.site[1]
        return len(state.turns) + 1 / (1 + self.steps(leg, target))

    def valid_loop(self, state, home_turn):
        arrival = home_turn.arrival
        for item in (*state.legs[0].paths, state.turns[0], *state.legs[1].paths, home_turn):
            arrival = self.roads.replay(arrival, item.edges)
            if arrival is None:
                return False
        return arrival == home_turn.arrival

    @lru_cache(maxsize=20_000)
    def actions(self, state):
        leg = state.legs[-1]
        start = leg.stops[-1]
        c = self.config
        target, next_stop = state.outer if len(state.legs) == 1 else state.site[::-1]
        elapsed = sum(item.minutes for item in state.legs + state.turns)
        if start == target:
            if len(leg.stops) < 2 or leg.covers != self.required:
                return ()
            paths = self.roads.paths(start, leg.arrival, c["turnaround_m"]).get(next_stop, ())
            return tuple(replace(state, turns=(*state.turns, path),
                                 legs=(*state.legs, self.begin(next_stop, path.arrival))
                                      if len(state.legs) == 1 else state.legs)
                         for path in paths
                         if (len(state.legs) == 1 or self.valid_loop(state, path))
                         and path.minutes <= c["turnaround_min"] and elapsed + path.minutes
                         + (c["dwell_min"] if len(state.legs) == 1 else 0) <= c["roundtrip_min"])
        if len(leg.stops) >= c["stop_limit"]:
            return ()
        limit = min(c["spacing_max_m"], c["leg_distance_m"] - leg.meters)
        options = []
        for dest, paths in self.roads.paths(start, leg.arrival, limit).items():
            if dest in leg.stops:
                continue
            stop = self.roads.stops[dest]
            covers = leg.covers | stop.covers
            goal = self.roads.stops[target]
            # Straight-line remaining distance is an optimistic completion bound.
            lower_bound = hypot(*(a - b for a, b in zip(stop.xy, goal.xy)))
            if dest == target and covers != self.required:
                continue
            for path in paths:
                minutes = path.minutes + c["dwell_min"]
                if (path.meters < c["spacing_min_m"] or leg.meters + path.meters + lower_bound > c["leg_distance_m"]
                    or leg.minutes + minutes + lower_bound * .06 / c["new_bus_speed_kmh"] > c["leg_time_min"]
                    or elapsed + minutes > c["roundtrip_min"]):
                    continue
                next_leg = Leg((*leg.stops, dest), (*leg.paths, path), leg.meters + path.meters,
                               leg.minutes + minutes, covers, path.arrival)
                if self.can_finish(next_leg, target):
                    options.append(replace(state, legs=(*state.legs[:-1], next_leg)))
        return tuple(options)


class Budget:
    def __init__(self, evaluator, limit):
        self.evaluator, self.limit = evaluator, limit
        self.used, self.best = 0, None
        self.trace = []
        self.routes = set()

    @property
    def unique_count(self):
        return len(self.routes)

    def score(self, state):
        if self.used >= self.limit:
            raise RuntimeError("Completed route evaluation budget exhausted")
        self.used += 1
        signature = tuple((leg.stops, tuple(path.edges for path in leg.paths)) for leg in state.legs)
        self.routes.add((signature, tuple(path.edges for path in state.turns)))
        result = self.evaluator.score(state)
        if self.best is None or result["score"] > self.best[0]["score"]:
            self.best = result, state
        self.trace.append(self.best[0]["score"])
        return result["score"]


def beam_priority(env, state, benefit):
    leg = state.legs[-1]
    covered = sum(len(item.covers) for item in state.legs) / (2 * len(env.required))
    remaining = max(0., 1 - leg.minutes / env.config["leg_time_min"])
    goal = state.outer[0] if len(state.legs) == 1 else state.site[1]
    xy = env.roads.stops[leg.stops[-1]].xy
    distance = hypot(*(a - b for a, b in zip(xy, env.roads.stops[goal].xy)))
    progress = 1 - min(1., distance / env.config["leg_distance_m"])
    return benefit + .25 * covered + .025 * remaining + .10 * progress + .10 * env.preference(state)


def beam(env, evaluator, budget_limit, width, seed):
    started = perf_counter()
    budget = Budget(evaluator, budget_limit)
    rng = Random(seed)
    partial = expanded = 0

    def rank(state):
        nonlocal partial
        partial += 1
        return beam_priority(env, state, evaluator.partial(state)), rng.random()

    frontier = nlargest(width, env.starts, key=rank)
    while frontier and budget.used < budget.limit:
        next_states = []
        for state in frontier:
            expanded += 1
            for child in env.actions(state):
                if len(child.turns) == 2:
                    budget.score(child)
                    if budget.used == budget.limit:
                        return budget, {"expanded": expanded, "partial": partial, "seconds": perf_counter() - started}
                else:
                    next_states.append(child)
        frontier = nlargest(width, next_states, key=rank)
    return budget, {"expanded": expanded, "partial": partial, "seconds": perf_counter() - started}


def monte_carlo(env, evaluator, budget_limit, episodes, epsilon, seed, *, learn=True):
    started = perf_counter()
    rng = Random(seed)
    budget = Budget(evaluator, budget_limit)
    q, visits = {}, {}
    discovered, expanded = 0, 0

    def choose(parent, options):
        if rng.random() < epsilon:
            return rng.choice(options)
        values = [q.get((parent, option), 0.) for option in options]
        best = max(values)
        ties = [option for option, value in zip(options, values) if value == best]
        if parent is not None:
            preference = max(map(env.preference, ties))
            ties = [option for option in ties if env.preference(option) == preference]
        return rng.choice(ties)

    # Tabular discounted-return control, with gamma=1 and terminal rewards only.
    for completed_episodes in range(1, episodes + 1):
        state = choose(None, env.starts)
        transitions = [(None, state)]
        while len(state.turns) < 2:
            expanded += 1
            options = env.actions(state)
            if not options:
                break
            child = choose(state, options)
            transitions.append((state, child))
            state = child
        reward = -1.
        if len(state.turns) == 2:
            discovered += 1
            reward = budget.score(state)
        if learn:
            for key in dict.fromkeys(transitions):
                visits[key] = visits.get(key, 0) + 1
                q[key] = q.get(key, 0.) + (reward - q.get(key, 0.)) / visits[key]
        if budget.used == budget.limit:
            break
    return budget, {"episodes": completed_episodes, "expanded": expanded, "successful": discovered,
                    "seconds": perf_counter() - started}
