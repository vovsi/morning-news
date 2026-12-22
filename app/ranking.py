"""Pure math of the learning filter systems: scoring news by the user's marks and choosing what to show.

One user means no "people like you also read": only content-based methods work here.
- similar(): 2.0 — nearest examples. A news is as interesting as the marked news closest to it in meaning.
- learned(): 3.0 — Bayesian logistic regression over the meaning and the channel of a news. It knows how
  unsure it is about every news, as contextual bandits (LinUCB) do.
- select(): common to all systems — the best news within the budget, plus a few the system is unsure about,
  so that it keeps learning and doesn't lock the user in a bubble.

Vectors are unit-length text embeddings (rows of a matrix).
"""
import math
from dataclasses import dataclass

import numpy as np

NEUTRAL = 0.5  # nothing is known about a news


@dataclass(frozen=True)
class Score:
    value: float          # 0..1: how likely the news interests the user
    doubt: float = 0.0    # 0..1: how little the system knows about news like this
    example: int | None = None  # index of the closest example (2.0)
    reason: str = ""      # in the AI's words (4.0)


@dataclass(frozen=True)
class Examples:
    """What the system has learned from: marked and seen news."""
    vectors: np.ndarray            # (n, d)
    liked: np.ndarray              # (n,) 1.0 interesting, 0.0 not
    weights: np.ndarray            # (n,) how much each example counts
    sources: list[str]             # (n,) channel of each, "" for none

    def __len__(self) -> int:
        return len(self.weights)


# ---------- 2.0: nearest examples ----------

# bge-m3 gives 0.25–0.4 to unrelated news and 0.55+ to news on one topic: less than this is not a relation.
SIMILAR_FROM = 0.35
SIMILAR_NEIGHBOURS = 12
# Weight of "nothing is known": pulls news with few or distant examples to NEUTRAL.
SIMILAR_PRIOR = 0.08


def similar(vectors: np.ndarray, examples: Examples) -> list[Score]:
    if not len(examples):
        return [Score(NEUTRAL, 1.0) for _ in range(len(vectors))]
    closeness = vectors @ examples.vectors.T
    pull = np.clip((closeness - SIMILAR_FROM) / (1 - SIMILAR_FROM), 0, 1) * examples.weights
    result = []
    for row in pull:
        near = np.argsort(-row)[:SIMILAR_NEIGHBOURS]
        total = float(row[near].sum())
        liked = float((row[near] * examples.liked[near]).sum())
        value = (SIMILAR_PRIOR * NEUTRAL + liked) / (SIMILAR_PRIOR + total)
        # The example that explains the verdict: the strongest one on the winning side.
        side = near[examples.liked[near] == (1.0 if value >= NEUTRAL else 0.0)]
        example = int(side[0]) if len(side) and row[side[0]] > 0 else None
        result.append(Score(value, SIMILAR_PRIOR / (SIMILAR_PRIOR + total), example))
    return result


# ---------- 3.0: Bayesian logistic regression ----------

# How freely each group of features moves the verdict away from "unknown" (std of the prior on its weights).
MEANING_SCALE = 3.0
CHANNEL_SCALE = 0.7
BIAS_SCALE = 1.5
NEWTON_STEPS = 25
NEWTON_TOLERANCE = 1e-6


def _design(vectors: np.ndarray, sources: list[str], centre: np.ndarray, channels: list[str]) -> np.ndarray:
    """Feature rows (meaning, channel, bias), scaled so that every weight has the same N(0, 1) prior."""
    index = {name: i for i, name in enumerate(channels)}
    source = np.zeros((len(sources), len(channels)))
    for row, name in enumerate(sources):
        if name in index:
            source[row, index[name]] = 1.0
    bias = np.full((len(sources), 1), BIAS_SCALE)
    return np.hstack([(vectors - centre) * MEANING_SCALE, source * CHANNEL_SCALE, bias])


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-np.clip(x, -30, 30)))


def learned(vectors: np.ndarray, sources: list[str], examples: Examples) -> list[Score]:
    """Probability that the user is interested in each news, and how unsure the model is about it.

    Works in the space of examples (kernel form): a few hundred examples are far fewer than the features.
    """
    if not len(examples):
        return [Score(NEUTRAL, 1.0) for _ in range(len(vectors))]
    channels = sorted({name for name in examples.sources if name})
    centre = np.vstack([examples.vectors, vectors]).mean(axis=0)
    known = _design(examples.vectors, examples.sources, centre, channels)
    new = _design(vectors, sources, centre, channels)
    kernel = known @ known.T
    weights, target = examples.weights, examples.liked

    # Newton's method for the most likely model (Laplace approximation of a Gaussian process classifier).
    latent = np.zeros(len(examples))
    eye = np.eye(len(examples))
    for _ in range(NEWTON_STEPS):
        p = _sigmoid(latent)
        curve = np.maximum(weights * p * (1 - p), 1e-9)
        gradient = weights * (target - p)
        root = np.sqrt(curve)
        b = curve * latent + gradient
        inner = eye + root[:, None] * kernel * root[None, :]
        step = b - root * np.linalg.solve(inner, root * (kernel @ b))
        updated = kernel @ step
        done = float(np.abs(updated - latent).max()) < NEWTON_TOLERANCE
        latent = updated
        if done:
            break
    p = _sigmoid(latent)
    root = np.sqrt(np.maximum(weights * p * (1 - p), 1e-9))
    cross = new @ known.T
    mean = cross @ (weights * (target - p))
    prior = np.einsum("ij,ij->i", new, new)
    solved = np.linalg.solve(eye + root[:, None] * kernel * root[None, :], root[:, None] * cross.T)
    variance = np.maximum(prior - np.einsum("ij,ji->i", cross * root[None, :], solved), 0)
    # The wider the uncertainty, the closer the probability is to 0.5.
    value = _sigmoid(mean / np.sqrt(1 + math.pi * variance / 8))
    doubt = np.sqrt(variance / np.maximum(prior, 1e-9))
    return [Score(float(v), float(min(d, 1.0))) for v, d in zip(value, doubt)]


# ---------- choosing what to show ----------

# Worse news don't fill up an unspent budget: quiet days bring fewer news.
SHOW_FROM = 0.3
# Share of the budget given to news the system is unsure about.
EXPLORE_SHARE = 0.1


@dataclass(frozen=True)
class Choice:
    shown: frozenset[int]
    explored: frozenset[int]  # those of `shown` that are there only to learn the user's taste


def select(scores: list[Score], budget: int) -> Choice:
    """Indexes of the news to show: the best ones, and a few the system is unsure about.

    Half of the budget is always shown: after many "not interesting" marks every score is low,
    and an empty feed would teach the system nothing.
    """
    best = sorted(range(len(scores)), key=lambda i: (-scores[i].value, i))
    explore = int(budget * EXPLORE_SHARE + 0.5)
    fit = sum(s.value >= SHOW_FROM for s in scores)
    top = best[:min(budget - explore, max(fit, math.ceil(budget / 2)))]
    rest = best[len(top):]
    unsure = sorted(rest, key=lambda i: (-(scores[i].doubt + scores[i].value), i))[:explore]
    # A news that would be in the feed anyway is not an experiment.
    deserved = {i for i in best[:budget] if scores[i].value >= SHOW_FROM}
    return Choice(frozenset([*top, *unsure]), frozenset(i for i in unsure if i not in deserved))


def day_budget(per_day: int, hours: float) -> int:
    """How many news to show for a period of this many hours."""
    return max(1, math.ceil(per_day * hours / 24))
