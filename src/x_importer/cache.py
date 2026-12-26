import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from x_importer import config

JST = ZoneInfo("Asia/Tokyo")


def _cache_dir() -> Path:
    return config.get_cache_dir()


def _cache_path(date_str: str) -> Path:
    """日付ごとのキャッシュファイルパス (e.g., '2026-02-19' -> '.../20260219.json')"""
    return _cache_dir() / f"{date_str.replace('-', '')}.json"


def _dates_in_range(start: datetime, end: datetime) -> list[str]:
    """start ~ end (exclusive) の範囲に含まれる JST 日付のリストを返す"""
    start_jst = start.astimezone(JST).replace(hour=0, minute=0, second=0, microsecond=0)
    end_jst = end.astimezone(JST)
    dates: list[str] = []
    current = start_jst
    while current < end_jst:
        dates.append(current.strftime("%Y-%m-%d"))
        current += timedelta(days=1)
    return dates


def _group_tweets_by_date(tweets: list[dict]) -> dict[str, list[dict]]:
    """ツイートを JST 日付でグルーピング"""
    groups: dict[str, list[dict]] = {}
    for tweet in tweets:
        dt = datetime.fromisoformat(tweet["created_at"]).astimezone(JST)
        date_key = dt.strftime("%Y-%m-%d")
        groups.setdefault(date_key, []).append(tweet)
    return groups


def _validate_cache(data: dict) -> bool:
    """キャッシュ JSON の構造を検証"""
    if not isinstance(data, dict):
        return False
    if "tweets" not in data or not isinstance(data["tweets"], list):
        return False
    if "includes" in data and not isinstance(data["includes"], dict):
        return False
    for tweet in data["tweets"]:
        if not isinstance(tweet, dict):
            return False
        if "id" not in tweet or "text" not in tweet:
            return False
    return True


def _merge_includes(base: dict, new: dict) -> dict:
    """includes を重複なしでマージ"""
    merged = {k: list(v) for k, v in base.items()}
    for key, values in new.items():
        existing = merged.setdefault(key, [])
        id_field = "media_key" if key == "media" else "id"
        existing_ids = {item.get(id_field, item.get("id", "")) for item in existing}
        for item in values:
            item_id = item.get(id_field, item.get("id", ""))
            if item_id not in existing_ids:
                existing.append(item)
                existing_ids.add(item_id)
    return merged


def load(start: datetime, end: datetime) -> dict | None:
    """範囲内の全日付のキャッシュを結合して返す。1日でも欠けていれば None。"""
    dates = _dates_in_range(start, end)
    if not dates:
        return None

    all_tweets: list[dict] = []
    merged_includes: dict = {}

    for date_str in dates:
        path = _cache_path(date_str)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        if not _validate_cache(data):
            return None
        all_tweets.extend(data["tweets"])
        merged_includes = _merge_includes(merged_includes, data.get("includes", {}))

    return {"tweets": all_tweets, "includes": merged_includes}


def save(data: dict) -> list[Path]:
    """ツイートを JST 日付でグルーピングし、日付ごとにキャッシュ保存。"""
    cache_dir = _cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)

    tweets = data.get("tweets", [])
    includes = data.get("includes", {})
    groups = _group_tweets_by_date(tweets)
    paths: list[Path] = []

    for date_str, day_tweets in groups.items():
        day_data = {"tweets": day_tweets, "includes": includes}
        path = _cache_path(date_str)
        path.write_text(
            json.dumps(day_data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        paths.append(path)

    rt_ids = extract_retweeted_ids(tweets)
    if rt_ids:
        save_retweeted_ids(rt_ids)

    return paths


def extract_retweeted_ids(tweets: list[dict]) -> set[str]:
    """ツイート群から純粋なリツイート元のツイート ID を抽出する"""
    rt_ids: set[str] = set()
    for tweet in tweets:
        for ref in tweet.get("referenced_tweets", []):
            if ref.get("type") == "retweeted" and ref.get("id"):
                rt_ids.add(str(ref["id"]))
    return rt_ids


def _retweeted_ids_path() -> Path:
    return _cache_dir() / "retweeted_ids.json"


def load_retweeted_ids() -> set[str]:
    """保存済み + 日次キャッシュ JSON 内のリツイート元ツイート ID の集合を返す"""
    rt_ids: set[str] = set()

    state_path = _retweeted_ids_path()
    if state_path.exists():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("retweeted_ids"), list):
                rt_ids.update(str(i) for i in data["retweeted_ids"])
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass

    cache_dir = _cache_dir()
    if cache_dir.exists():
        for path in cache_dir.glob("[0-9]" * 8 + ".json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if isinstance(data, dict) and isinstance(data.get("tweets"), list):
                rt_ids.update(extract_retweeted_ids(data["tweets"]))

    return rt_ids


def save_retweeted_ids(retweeted_ids: set[str]) -> Path:
    """リツイート元ツイート ID を既存とマージして保存する"""
    existing: set[str] = set()
    path = _retweeted_ids_path()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("retweeted_ids"), list):
                existing = {str(i) for i in data["retweeted_ids"]}
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass
    merged = sorted(existing | retweeted_ids)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"retweeted_ids": merged}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def _likes_state_path() -> Path:
    return _cache_dir() / "likes_state.json"


def _likes_cache_path(date_str: str) -> Path:
    return _cache_dir() / "likes" / f"{date_str.replace('-', '')}.json"


def load_liked_ids() -> set[str]:
    """取得済みいいねツイート ID の集合を返す"""
    path = _likes_state_path()
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return set()
    if not isinstance(data, dict):
        return set()
    ids = data.get("liked_ids", [])
    if not isinstance(ids, list):
        return set()
    return {str(i) for i in ids}


def save_liked_ids(liked_ids: set[str]) -> Path:
    """取得済みいいねツイート ID を既存とマージして保存する"""
    existing = load_liked_ids()
    merged = sorted(existing | liked_ids)
    path = _likes_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"liked_ids": merged}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def load_likes_for_date(date_str: str) -> dict | None:
    """指定日 (YYYY-MM-DD) のいいねキャッシュを読み込む"""
    path = _likes_cache_path(date_str)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not _validate_cache(data):
        return None
    return data


def save_likes(data: dict) -> list[Path]:
    """いいねツイートを元の投稿日 (JST) ごとにマージ保存する"""
    tweets = data.get("tweets", [])
    includes = data.get("includes", {})
    groups = _group_tweets_by_date(tweets)
    paths: list[Path] = []

    for date_str, day_tweets in groups.items():
        path = _likes_cache_path(date_str)
        path.parent.mkdir(parents=True, exist_ok=True)

        existing = load_likes_for_date(date_str)
        if existing:
            existing_ids = {t["id"] for t in existing["tweets"]}
            merged_tweets = list(existing["tweets"])
            for t in day_tweets:
                if t["id"] not in existing_ids:
                    merged_tweets.append(t)
                    existing_ids.add(t["id"])
            merged_includes = _merge_includes(existing.get("includes", {}), includes)
        else:
            merged_tweets = day_tweets
            merged_includes = includes

        day_data = {"tweets": merged_tweets, "includes": merged_includes}
        path.write_text(
            json.dumps(day_data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        paths.append(path)

    return paths
