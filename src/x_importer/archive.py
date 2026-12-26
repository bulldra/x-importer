"""X (Twitter) アーカイブからツイートを復元するモジュール"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

UTC = ZoneInfo("UTC")


def _parse_js_file(content: str) -> list[dict]:
    """X archive JS ファイルをパースしてリストを返す。

    形式: window.YTD.xxx.part0 = [{...}, ...]
    """
    match = re.search(r"=\s*(\[.*\])\s*$", content, re.DOTALL)
    if not match:
        raise ValueError("archive JS ファイルのパースに失敗しました")
    return json.loads(match.group(1))


def _parse_twitter_date(date_str: str) -> str:
    """Twitter 日付形式 → ISO 8601 変換。

    入力例: "Mon Jan 01 12:00:00 +0000 2024"
    """
    dt = datetime.strptime(date_str, "%a %b %d %H:%M:%S %z %Y")
    return dt.isoformat()


def _get_username(archive_dir: Path) -> str:
    account_js = archive_dir / "data" / "account.js"
    if account_js.exists():
        data = _parse_js_file(account_js.read_text(encoding="utf-8"))
        return data[0]["account"]["username"]
    return "unknown"


def _convert_tweet(tweet_data: dict, username: str) -> dict:
    """アーカイブ形式のツイートを内部形式（API 形式互換）に変換する。"""
    tweet = tweet_data.get("tweet", tweet_data)
    tweet_id = tweet.get("id_str") or str(tweet.get("id", ""))

    entities = tweet.get("entities", {})
    url_entities = [
        {
            "url": u["url"],
            "expanded_url": u.get("expanded_url", u["url"]),
            "display_url": u.get("display_url", ""),
        }
        for u in entities.get("urls", [])
    ]

    result: dict = {
        "id": tweet_id,
        "text": tweet.get("full_text", tweet.get("text", "")),
        "created_at": _parse_twitter_date(tweet["created_at"]),
        "author_id": tweet.get("user_id_str", ""),
        "_author_username": username,
        "public_metrics": {
            "like_count": int(tweet.get("favorite_count", 0)),
            "retweet_count": int(tweet.get("retweet_count", 0)),
            "reply_count": int(tweet.get("reply_count", 0)),
            "impression_count": 0,
        },
        "entities": {"urls": url_entities},
    }

    # 参照ツイート（リプライ先・引用元）
    referenced_tweets: list[dict] = []
    reply_id = tweet.get("in_reply_to_status_id_str", "")
    if reply_id:
        referenced_tweets.append({"type": "replied_to", "id": reply_id})
    q_id = tweet.get("quoted_status_id_str", "")
    if q_id:
        referenced_tweets.append({"type": "quoted", "id": q_id})
    if referenced_tweets:
        result["referenced_tweets"] = referenced_tweets

    # メディア添付（entities.media の id_str を media_key として使用）
    media_keys = [m["id_str"] for m in entities.get("media", [])]
    if media_keys:
        result["attachments"] = {"media_keys": media_keys}

    return result


def _build_media_map(
    tweets_raw: list[dict],
    archive_dir: Path,
    output_dir: Path,
) -> dict[str, str]:
    """アーカイブ内メディアを output_dir/media/ にコピーして media_map を返す。

    Returns:
        {media_key: "media/filename.ext"}
    """
    media_map: dict[str, str] = {}

    # tweets_media ディレクトリを探す（新旧両方の命名に対応）
    for candidate in ("tweets_media", "tweet_media"):
        tweets_media_dir = archive_dir / "data" / candidate
        if tweets_media_dir.exists():
            break
    else:
        return media_map

    # tweet_id → ファイルリストのインデックスを構築
    files_by_tweet: dict[str, list[Path]] = {}
    for f in sorted(tweets_media_dir.iterdir()):
        parts = f.name.split("-", 1)
        if len(parts) == 2:
            files_by_tweet.setdefault(parts[0], []).append(f)

    media_output_dir = output_dir / "media"
    media_output_dir.mkdir(parents=True, exist_ok=True)

    for tweet_data in tweets_raw:
        tweet = tweet_data.get("tweet", tweet_data)
        tweet_id = tweet.get("id_str") or str(tweet.get("id", ""))
        media_entities = tweet.get("entities", {}).get("media", [])
        tweet_files = files_by_tweet.get(tweet_id, [])

        for i, media in enumerate(media_entities):
            media_key = media["id_str"]
            if media_key in media_map:
                continue

            # インデックスで対応付け、次に URL basename でフォールバック
            src: Path | None = tweet_files[i] if i < len(tweet_files) else None
            if src is None:
                url = media.get("media_url_https") or media.get("media_url", "")
                url_basename = Path(url).name
                for f in tweet_files:
                    if url_basename and url_basename in f.name:
                        src = f
                        break

            if src:
                dest = media_output_dir / src.name
                if not dest.exists():
                    shutil.copy2(src, dest)
                media_map[media_key] = f"media/{src.name}"

    return media_map


def _find_archive_dir(temp_dir: str) -> Path:
    """ZIP 展開後のアーカイブルートを特定する。"""
    archive_dir = Path(temp_dir)
    # 展開後の唯一のサブディレクトリがあればそれをルートとする
    subdirs = [p for p in archive_dir.iterdir() if p.is_dir()]
    if len(subdirs) == 1:
        return subdirs[0]
    return archive_dir


def _safe_extract_zip(archive_path: Path, dest_dir: str) -> None:
    """パストラバーサル（Zip Slip）を防止しつつ ZIP を展開する。"""
    dest_root = Path(dest_dir).resolve()
    with zipfile.ZipFile(archive_path) as zf:
        for member in zf.infolist():
            target = (dest_root / member.filename).resolve()
            if not target.is_relative_to(dest_root):
                raise ValueError(f"不正な ZIP パスを検出しました: {member.filename}")
        zf.extractall(dest_root)


def parse_archive(
    archive_path: Path,
    output_dir: Path,
    start: datetime | None = None,
    end: datetime | None = None,
) -> tuple[list[dict], dict, str, dict[str, str]]:
    """X アーカイブをパースして内部形式に変換する。

    Args:
        archive_path: アーカイブの ZIP ファイルまたは展開済みディレクトリのパス
        output_dir: メディアの出力先ディレクトリ
        start: 取得開始日時（UTC）。None の場合は全件
        end: 取得終了日時（UTC, exclusive）。None の場合は全件

    Returns:
        (tweets, includes, username, media_map)
    """
    temp_dir: str | None = None
    archive_dir = archive_path

    if archive_path.is_file():
        if archive_path.suffix != ".zip":
            raise ValueError(f"ZIP ファイルを指定してください: {archive_path}")
        temp_dir = tempfile.mkdtemp()

    try:
        if temp_dir is not None:
            _safe_extract_zip(archive_path, temp_dir)
            archive_dir = _find_archive_dir(temp_dir)

        username = _get_username(archive_dir)

        # tweets.js を探す（新旧両方の命名に対応）
        tweets_js: Path | None = None
        for candidate in ("tweets.js", "tweet.js"):
            path = archive_dir / "data" / candidate
            if path.exists():
                tweets_js = path
                break
        if tweets_js is None:
            raise FileNotFoundError(
                f"tweets.js が見つかりません: {archive_dir / 'data'}"
            )

        tweets_raw = _parse_js_file(tweets_js.read_text(encoding="utf-8"))

        # 全ツイートを内部形式に変換
        all_tweets = [_convert_tweet(td, username) for td in tweets_raw]

        # 日付フィルタリング
        if start or end:
            filtered: list[dict] = []
            for tweet in all_tweets:
                dt = datetime.fromisoformat(tweet["created_at"]).astimezone(UTC)
                if start and dt < start:
                    continue
                if end and dt >= end:
                    continue
                filtered.append(tweet)
            tweets = filtered
        else:
            tweets = all_tweets

        # includes.tweets: メインリスト以外の全ツイート（参照ツイートとして使用）
        main_ids = {t["id"] for t in tweets}
        includes_tweets = [t for t in all_tweets if t["id"] not in main_ids]

        includes = {
            "users": [{"id": "", "username": username}],
            "tweets": includes_tweets,
            "media": [],
        }

        # メディアマップ構築（ファイルコピー込み）
        media_map = _build_media_map(tweets_raw, archive_dir, output_dir)

        return tweets, includes, username, media_map
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
