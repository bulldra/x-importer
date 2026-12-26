from types import SimpleNamespace
from unittest.mock import MagicMock

import tweepy

from x_importer.client import (
    FetchResult,
    fetch_liked_tweets,
    result_from_cache_dict,
    result_to_cache_dict,
)


class TestCacheRoundTrip:
    def test_roundtrip(self):
        original = FetchResult(
            tweets=[{"id": "1", "text": "hello"}],
            includes={"tweets": [{"id": "2", "text": "quoted"}]},
            request_count=1,
        )
        data = result_to_cache_dict(original)
        restored = result_from_cache_dict(data)

        assert restored.tweets == original.tweets
        assert restored.includes == original.includes
        assert restored.request_count == 0
        assert restored.from_cache is True

    def test_empty_result(self):
        original = FetchResult()
        data = result_to_cache_dict(original)
        restored = result_from_cache_dict(data)

        assert restored.tweets == []
        assert restored.includes == {}
        assert restored.from_cache is True


def _fake_tweet(tweet_id: str, text: str = "hello", author_id: str = "100") -> tweepy.Tweet:
    return tweepy.Tweet(
        data={
            "id": tweet_id,
            "text": text,
            "author_id": author_id,
            "created_at": "2026-02-20T01:00:00.000Z",
            "edit_history_tweet_ids": [tweet_id],
        }
    )


def _fake_user(user_id: str, username: str) -> tweepy.User:
    return tweepy.User(data={"id": user_id, "name": username, "username": username})


class TestFetchLikedTweets:
    def test_stops_at_known_id(self):
        client = MagicMock()
        client.get_liked_tweets.return_value = SimpleNamespace(
            data=[
                _fake_tweet("300", "newest"),
                _fake_tweet("200", "known"),
                _fake_tweet("100", "older"),
            ],
            includes={"users": [_fake_user("100", "alice")]},
            meta={"next_token": "tok1"},
        )

        result = fetch_liked_tweets(client, "me1", known_ids={"200"}, max_tweets=100)

        assert [t["id"] for t in result.tweets] == ["300"]
        assert result.request_count == 1
        assert result.api_reads == 3
        assert result.includes["users"][0]["username"] == "alice"
        # 差分取得の初回ページは max_results=20 に抑える
        call_kwargs = client.get_liked_tweets.call_args.kwargs
        assert call_kwargs["max_results"] == 20
        assert "author_id" in call_kwargs["expansions"]

    def test_initial_fetch_respects_max_tweets(self):
        client = MagicMock()
        client.get_liked_tweets.return_value = SimpleNamespace(
            data=[_fake_tweet(str(i)) for i in range(10)],
            includes=None,
            meta={"next_token": "more"},
        )

        result = fetch_liked_tweets(client, "me1", known_ids=set(), max_tweets=5)

        assert len(result.tweets) == 5
        assert result.request_count == 1
        assert client.get_liked_tweets.call_args.kwargs["max_results"] == 5

    def test_pagination_until_no_next_token(self):
        client = MagicMock()
        client.get_liked_tweets.side_effect = [
            SimpleNamespace(
                data=[_fake_tweet("2"), _fake_tweet("1")],
                includes=None,
                meta={"next_token": "page2"},
            ),
            SimpleNamespace(
                data=[_fake_tweet("0")],
                includes=None,
                meta={},
            ),
        ]

        result = fetch_liked_tweets(client, "me1", known_ids=set(), max_tweets=100)

        assert [t["id"] for t in result.tweets] == ["2", "1", "0"]
        assert result.request_count == 2
        assert result.api_reads == 3
