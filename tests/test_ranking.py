"""Scoring by marks (2.0 and 3.0) and choosing the news to show."""
import numpy as np
import pytest

from app import ranking
from app.ranking import Examples, Score, day_budget, learned, select, similar

RNG = np.random.default_rng(0)
TOPICS = RNG.normal(size=(3, 64))  # politics, science, sport


def _news(topic: int, n: int) -> np.ndarray:
    vectors = TOPICS[topic] + RNG.normal(scale=0.5, size=(n, 64))
    return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def _examples(sources: tuple[str, str] = ("a", "a")) -> Examples:
    """Ten politics news disliked, ten science news liked."""
    return Examples(
        vectors=np.vstack([_news(0, 10), _news(1, 10)]),
        liked=np.array([0.0] * 10 + [1.0] * 10),
        weights=np.ones(20),
        sources=[sources[0]] * 10 + [sources[1]] * 10,
    )


def _score(system: str, vectors: np.ndarray, examples: Examples, source: str = "a") -> list[Score]:
    return similar(vectors, examples) if system == "similar" else learned(vectors, [source] * len(vectors), examples)


@pytest.mark.parametrize("system", ["similar", "learned"])
def test_disliked_topic_scores_low_and_liked_one_high(system):
    examples = _examples()
    disliked, liked = _score(system, _news(0, 5), examples), _score(system, _news(1, 5), examples)
    assert max(s.value for s in disliked) < 0.4
    assert min(s.value for s in liked) > 0.6


@pytest.mark.parametrize("system", ["similar", "learned"])
def test_unknown_topic_is_neutral_and_doubtful(system):
    examples = _examples()
    unknown, known = _score(system, _news(2, 1), examples)[0], _score(system, _news(0, 1), examples)[0]
    assert abs(unknown.value - 0.5) < 0.15
    assert unknown.doubt > known.doubt


@pytest.mark.parametrize("system", ["similar", "learned"])
def test_no_examples_means_neutral(system):
    empty = Examples(np.zeros((0, 0)), np.array([]), np.array([]), [])
    assert _score(system, _news(0, 2), empty) == [Score(0.5, 1.0)] * 2


def test_learned_model_uses_the_channel():
    examples = _examples(sources=("boring", "good"))
    vectors = _news(2, 1)
    assert learned(vectors, ["good"], examples)[0].value > learned(vectors, ["boring"], examples)[0].value


def test_similar_names_the_closest_example():
    examples = _examples()
    score = similar(examples.vectors[3:4], examples)[0]
    assert score.example == 3


def test_select_keeps_the_budget_and_takes_the_best():
    scores = [Score(i / 100) for i in range(100)]
    choice = select(scores, 20)
    assert len(choice.shown) == 20
    assert set(range(82, 100)) <= choice.shown


def test_select_explores_doubtful_news():
    scores = [Score(0.9 - i / 1000) for i in range(30)] + [Score(0.5, doubt=1.0), Score(0.1, doubt=0.0)]
    choice = select(scores, 10)
    assert 30 in choice.shown and choice.explored == {30}
    assert 31 not in choice.shown


def test_select_leaves_out_uninteresting_news_when_there_is_room():
    scores = [Score(0.9)] * 8 + [Score(0.05)] * 10
    choice = select(scores, 12)
    assert set(range(8)) <= choice.shown
    assert len(choice.shown) == 8 + int(12 * ranking.EXPLORE_SHARE + 0.5)


def test_select_never_leaves_the_feed_empty():
    choice = select([Score(0.05)] * 50, 10)
    assert len(choice.shown) >= 5


def test_select_with_fewer_news_than_the_budget():
    assert select([Score(0.8), Score(0.7)], 10).shown == {0, 1}
    assert select([], 10).shown == frozenset()


def test_day_budget_follows_the_period():
    assert day_budget(35, 24) == 35
    assert day_budget(35, 12) == 18
    assert day_budget(35, 0) == 1
