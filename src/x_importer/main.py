import argparse
import logging
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import tweepy

from x_importer import cache, config
from x_importer.archive import parse_archive
from x_importer.client import (
    FetchResult,
    create_client,
    fetch_liked_tweets,
    fetch_missing_media,
    fetch_user_tweets,
    get_me,
    result_from_cache_dict,
    result_to_cache_dict,
)
from x_importer.formatter import (
    filter_retweeted_likes,
    write_liked_markdown_files,
    write_markdown_files,
)
from x_importer.media import download_media_for_tweets
from x_importer.url_resolver import resolve_titles_in_tweets

JST = ZoneInfo("Asia/Tokyo")
UTC = ZoneInfo("UTC")

COST_PER_READ = 0.005  # Pay-Per-Use: $0.005/tweet

logger = logging.getLogger("x_importer")


def _setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = "%(asctime)s [%(levelname)s] %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"

    logger.setLevel(logging.DEBUG)

    # コンソール出力
    console = logging.StreamHandler()
    console.setLevel(level)
    console.setFormatter(logging.Formatter(fmt, datefmt=datefmt))
    logger.addHandler(console)

    # ファイル出力（常に DEBUG レベル）
    log_dir = config.get_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"{datetime.now(JST):%Y-%m-%d}.log"
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(fmt, datefmt=datefmt))
    logger.addHandler(file_handler)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="X (Twitter) の投稿を取得して Obsidian に保存"
    )
    parser.add_argument(
        "date", nargs="?", type=str, help="取得日 (YYYY-MM-DD, JST)。省略時は前日"
    )
    parser.add_argument(
        "--end", type=str, help="終了日 (YYYY-MM-DD, JST)。date と組み合わせて期間指定"
    )
    parser.add_argument(
        "--refresh", action="store_true", help="キャッシュを無視してAPIから再取得"
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="詳細ログを表示"
    )
    parser.add_argument(
        "--archive", type=str, metavar="PATH",
        help="X アーカイブから復元 (ZIP ファイルまたは展開済みディレクトリ)。API 不使用",
    )
    parser.add_argument(
        "--no-likes", action="store_true", help="いいねの取得をスキップ"
    )
    parser.add_argument(
        "--likes-only", action="store_true", help="自分の投稿を取得せず、いいねのみ取得"
    )
    parser.add_argument(
        "--likes-limit", type=int, default=1000,
        help="いいね取得の上限件数 (デフォルト: 1000, 0 で無制限)",
    )
    return parser.parse_args()


def resolve_period(args: argparse.Namespace) -> tuple[datetime | None, datetime | None]:
    """date/--end 引数を UTC datetime に変換する。省略時は None を返す。"""
    if not args.date and not args.end:
        if getattr(args, "archive", None):
            # アーカイブモードで日付未指定 → 全件対象
            return None, None
        # API モードで日付未指定 → 前日
        today = datetime.now(JST).replace(hour=0, minute=0, second=0, microsecond=0)
        start = today - timedelta(days=1)
        end = today
        return start.astimezone(UTC), end.astimezone(UTC)

    today = datetime.now(JST).replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday = today - timedelta(days=1)

    if args.date:
        start = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=JST)
    else:
        start = yesterday

    if args.end:
        end = datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=JST)
    else:
        end = start + timedelta(days=1)

    return start.astimezone(UTC), end.astimezone(UTC)


def _run_archive_mode(
    args: argparse.Namespace,
    start: datetime | None,
    end: datetime | None,
) -> None:
    """X アーカイブから Markdown を生成する。"""
    archive_path = Path(args.archive).expanduser().resolve()
    if not archive_path.exists():
        logger.error("アーカイブが見つかりません: %s", archive_path)
        return

    output_dir = config.get_output_path()
    logger.info("アーカイブ読み込み中: %s", archive_path)

    tweets, includes, username, media_map = parse_archive(
        archive_path, output_dir, start=start, end=end
    )

    if not tweets:
        logger.info("該当期間の投稿はありませんでした")
        return

    logger.info("ユーザー: @%s", username)
    logger.info("取得件数: %d tweets", len(tweets))

    # URL タイトル解決（t.co 展開済み URL のタイトル取得）
    logger.info("URLタイトル解決中...")
    resolve_titles_in_tweets(tweets)

    # Markdown 出力
    written_files = write_markdown_files(tweets, includes, output_dir, username, media_map)

    for f in written_files:
        logger.info("出力先: %s", f)
    logger.info("完了")


def _run_likes(
    client: tweepy.Client,
    user_id: str,
    output_dir: Path,
    limit: int = 1000,
    refresh: bool = False,
    extra_retweeted_ids: set[str] | None = None,
) -> None:
    """いいねした投稿を差分取得し、RT 重複を除いて元の投稿日のファイルに追記する。"""
    known_ids = set() if refresh else cache.load_liked_ids()
    logger.info("いいね取得中...")
    likes_result = fetch_liked_tweets(
        client, user_id, known_ids=known_ids, max_tweets=limit
    )
    logger.debug(
        "いいねAPIリクエスト数: %d (reads: %d)",
        likes_result.request_count,
        likes_result.api_reads,
    )

    if likes_result.api_reads:
        cost = likes_result.api_reads * COST_PER_READ
        logger.info(
            "いいねAPI推定コスト: $%.3f (%d reads x $%.3f/read)",
            cost,
            likes_result.api_reads,
            COST_PER_READ,
        )

    if not likes_result.tweets:
        logger.info("新規のいいねはありませんでした")
        return

    # スキップした RT 重複分も含めて取得済み ID として記録（次回以降の再取得を防止）
    all_fetched_ids = {t["id"] for t in likes_result.tweets}

    # リツイートと重複するいいねを除外
    retweeted_ids = cache.load_retweeted_ids() | (extra_retweeted_ids or set())
    filtered_tweets = filter_retweeted_likes(
        likes_result.tweets, likes_result.includes, retweeted_ids, output_dir=output_dir
    )
    skipped_rt = len(likes_result.tweets) - len(filtered_tweets)
    if skipped_rt:
        logger.info("RT重複のためスキップ: %d tweets", skipped_rt)

    likes_result.tweets = filtered_tweets
    cache.save_liked_ids(all_fetched_ids)

    if not likes_result.tweets:
        logger.info("出力対象の新規いいねはありませんでした")
        return

    logger.info("いいねURLタイトル解決中...")
    resolve_titles_in_tweets(likes_result.tweets)

    extra = fetch_missing_media(client, likes_result)
    if extra:
        logger.debug("いいねメディア補完: %d リクエスト追加", extra)

    cache.save_likes(result_to_cache_dict(likes_result))

    logger.info("いいねメディアダウンロード中...")
    media_map = download_media_for_tweets(
        likes_result.tweets, likes_result.includes, output_dir
    )

    written_files = write_liked_markdown_files(
        likes_result.tweets, likes_result.includes, output_dir, media_map
    )

    logger.info("いいね取得件数: %d tweets", len(likes_result.tweets))
    for f in written_files:
        logger.info("いいね出力先: %s", f)


def main() -> None:
    args = parse_args()
    _setup_logging(verbose=args.verbose)

    start, end = resolve_period(args)

    # アーカイブモード
    if args.archive:
        _run_archive_mode(args, start, end)
        return

    # API モード
    config.validate()
    output_dir = config.get_output_path()

    # いいねのみモード
    if args.likes_only:
        client = create_client()
        me = get_me(client)
        logger.info("ユーザー: @%s (ID: %s)", me.username, me.id)
        _run_likes(client, me.id, output_dir, limit=args.likes_limit, refresh=args.refresh)
        logger.info("完了")
        return

    if start is None or end is None:
        raise ValueError("API モードでは取得期間が必須です")

    start_jst = start.astimezone(JST)
    end_jst = end.astimezone(JST)
    logger.info(
        "期間: %s JST -> %s JST", f"{start_jst:%Y-%m-%d %H:%M}", f"{end_jst:%Y-%m-%d %H:%M}"
    )

    # キャッシュ確認
    result: FetchResult | None = None
    if not args.refresh:
        cached = cache.load(start, end)
        if cached:
            result = result_from_cache_dict(cached)
            logger.info("キャッシュヒット")
    else:
        logger.debug("--refresh: キャッシュをスキップ")

    # API 取得
    client = create_client()
    me = get_me(client)
    if result is None:
        logger.info("ユーザー: @%s (ID: %s)", me.username, me.id)
        logger.info("API取得中...")
        result = fetch_user_tweets(client, me.id, start, end)
        logger.debug("APIリクエスト数: %d", result.request_count)
        if result.tweets:
            cache.save(result_to_cache_dict(result))
            logger.debug("キャッシュ保存完了")

    if not result.tweets:
        logger.info("該当期間の投稿はありませんでした")
    else:
        # URL タイトル解決
        logger.info("URLタイトル解決中...")
        resolve_titles_in_tweets(result.tweets)

        # referenced tweets のメディア補完取得
        extra = fetch_missing_media(client, result)
        if extra:
            logger.debug("メディア補完: %d リクエスト追加", extra)

        cache.save(result_to_cache_dict(result))

        # メディアダウンロード
        logger.info("メディアダウンロード中...")
        media_map = download_media_for_tweets(result.tweets, result.includes, output_dir)

        # Markdown 出力
        written_files = write_markdown_files(
            result.tweets, result.includes, output_dir, me.username, media_map
        )

        # 結果ログ
        tweet_count = len(result.tweets)
        if not result.from_cache:
            cost = tweet_count * COST_PER_READ
            logger.info(
                "API推定コスト: $%.3f (%d reads x $%.3f/read)",
                cost, tweet_count, COST_PER_READ,
            )
        logger.info("取得件数: %d tweets", tweet_count)
        for f in written_files:
            logger.info("出力先: %s", f)

    # いいね取得
    if not args.no_likes:
        own_rt_ids = cache.extract_retweeted_ids(result.tweets)
        _run_likes(
            client,
            me.id,
            output_dir,
            limit=args.likes_limit,
            refresh=args.refresh,
            extra_retweeted_ids=own_rt_ids,
        )

    logger.info("完了")
