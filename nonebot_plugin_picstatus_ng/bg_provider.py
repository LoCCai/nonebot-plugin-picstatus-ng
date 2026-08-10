import asyncio as aio
import mimetypes
import random
import sys
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterable, Callable
from pathlib import Path
from typing import Generic, NamedTuple, ParamSpec, TypeAlias, TypedDict, TypeVar

from cookit.loguru import warning_suppress
from httpx import AsyncClient, Response
from nonebot import get_driver, logger
from typing_extensions import override

from .config import BG_PRELOAD_CACHE_DIR, DEFAULT_BG_PATH, config

if sys.version_info >= (3, 11):
    from asyncio.taskgroups import TaskGroup
else:
    from taskgroup import TaskGroup  # ty:ignore[unresolved-import]


class BgBytesData(NamedTuple):
    data: bytes | None
    mime: str


class BgFileData(NamedTuple):
    path: Path | None
    mime: str


BgData: TypeAlias = BgBytesData | BgFileData

BGProviderType = Callable[[int], AsyncIterable[BgData]]
T = TypeVar("T")
TBP = TypeVar("TBP", bound=BGProviderType)
P = ParamSpec("P")

DEFAULT_MIME = "application/octet-stream"

registered_bg_providers: dict[str, BGProviderType] = {}


class BackgroundFetchError(RuntimeError):
    """A provider failed to return the requested number of backgrounds."""


def get_bg_files() -> list["Path"]:
    if not config.ps_bg_local_path.exists():
        logger.warning("Custom background path does not exist, fallback to default")
        return [DEFAULT_BG_PATH]
    if config.ps_bg_local_path.is_file():
        return [config.ps_bg_local_path]

    files = [x for x in config.ps_bg_local_path.glob("*") if x.is_file()]
    if not files:
        logger.warning("Custom background dir has no file in it, fallback to default")
        return [DEFAULT_BG_PATH]
    return files


BG_FILES = get_bg_files()


def refresh_bg_files():
    global BG_FILES
    BG_FILES = get_bg_files()


def bg_provider(name: str | None = None):
    def deco(func: TBP) -> TBP:
        provider_name = name or func.__name__
        if provider_name in registered_bg_providers:
            raise ValueError(f"Duplicate bg provider name `{provider_name}`")
        registered_bg_providers[provider_name] = func
        return func

    return deco


def iter_batch_sizes(size: int, max_size: int):
    if max_size <= 0:
        raise ValueError("max_size must be greater than zero")
    if size <= 0:
        return
    full_batches, remainder = divmod(size, max_size)
    for _ in range(full_batches):
        yield max_size
    if remainder:
        yield remainder


def background_proxy() -> str | None:
    if not config.ps_bg_use_proxy:
        return None
    return config.ps_bg_proxy if config.ps_bg_proxy is not None else config.proxy


def resp_to_bg_data(resp: Response):
    return BgBytesData(
        resp.content,
        (resp.headers.get("Content-Type") or DEFAULT_MIME),
    )


class CoIterator(ABC, Generic[T]):
    def __init__(self):
        self.queue = aio.Queue[T | None]()

    @abstractmethod
    async def run_tasks(self): ...

    async def run(self):
        try:
            await self.run_tasks()
        finally:
            # Never leave the consumer blocked when a provider task fails.
            await self.queue.put(None)

    async def __aiter__(self):
        async with TaskGroup() as t:
            t.create_task(self.run())
            while (x := await self.queue.get()) is not None:
                yield x


@bg_provider("loli")
class LoliBGProvider(CoIterator[BgData]):
    def __init__(self, num: int):
        super().__init__()
        self.num = num
        self.sem = aio.Semaphore(4)

    async def task_piece(self, cli: AsyncClient):
        async with self.sem:
            x = resp_to_bg_data(
                (await cli.get("https://www.loliapi.com/acg/pe/")).raise_for_status(),
            )
            await self.queue.put(x)

    @override
    async def run_tasks(self):
        async with AsyncClient(
            follow_redirects=True,
            proxy=background_proxy(),
            timeout=config.ps_req_timeout,
        ) as cli:
            await aio.gather(*(self.task_piece(cli) for _ in range(self.num)))


class LoliconRespDataUrls(TypedDict):
    original: str


class LoliconRespData(TypedDict):
    urls: LoliconRespDataUrls


class LoliconResp(TypedDict):
    data: list[LoliconRespData]


@bg_provider("lolicon")
class LoliconBGProvider(CoIterator[BgData]):
    def __init__(self, num: int):
        super().__init__()
        self.num = num
        self.sem = aio.Semaphore(4)
        self.url_queue = aio.Queue[str | None]()

    async def do_fetch_urls_piece(self, num: int, cli: AsyncClient):
        resp = await cli.get(
            "https://api.lolicon.app/setu/v2",
            params={
                "num": num,
                "r18": config.ps_bg_lolicon_r18_type,
                "proxy": "false",
                "excludeAI": "true",
            },
        )
        data: LoliconResp = resp.raise_for_status().json()
        for x in data["data"]:
            await self.url_queue.put(x["urls"]["original"])

    async def fetch_urls_task_f(self):
        async with AsyncClient(
            follow_redirects=True,
            proxy=background_proxy(),
            timeout=config.ps_req_timeout,
        ) as cli:
            for x in iter_batch_sizes(self.num, 20):
                await self.do_fetch_urls_piece(x, cli)
        await self.url_queue.put(None)

    async def fetch_image(self, url: str, cli: AsyncClient):
        async with self.sem:
            bg = resp_to_bg_data((await cli.get(url)).raise_for_status())
            await self.queue.put(bg)

    @override
    async def run_tasks(self):
        pixiv_client = AsyncClient(
            follow_redirects=True,
            proxy=background_proxy(),
            timeout=config.ps_req_timeout,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/119.0.0.0 "
                    "Safari/537.36"
                ),
                "Referer": "https://www.pixiv.net/",
            },
        )
        async with TaskGroup() as t, pixiv_client:
            t.create_task(self.fetch_urls_task_f())
            while (x := await self.url_queue.get()) is not None:
                t.create_task(self.fetch_image(x, pixiv_client))


@bg_provider()
async def local(num: int):
    if num <= 0:
        return
    # random.sample raises when an operator configures fewer files than the
    # preload count. Reusing local files is preferable to losing the fallback.
    files = (
        random.sample(BG_FILES, num)
        if num <= len(BG_FILES)
        else random.choices(BG_FILES, k=num)
    )
    # logger.debug(f"Chosen background `{files}`")
    for x in files:
        yield BgFileData(
            x,
            mimetypes.guess_type(x)[0] or DEFAULT_MIME,
        )


def create_none_bg():
    return BgBytesData(None, DEFAULT_MIME)


@bg_provider()
async def none(num: int):
    for _ in range(num):
        yield create_none_bg()


async def _fetch_bg_from_url(url: str, num: int) -> AsyncIterable[BgData]:
    sem = aio.Semaphore(4)
    async with AsyncClient(
        follow_redirects=True,
        proxy=background_proxy(),
        timeout=config.ps_req_timeout,
    ) as cli:
        queue: aio.Queue[BgData | None] = aio.Queue()

        async def fetch_one():
            async with sem:
                x = resp_to_bg_data(
                    (await cli.get(url)).raise_for_status(),
                )
                await queue.put(x)

        async def run_tasks():
            await aio.gather(*(fetch_one() for _ in range(num)))
            await queue.put(None)

        async with TaskGroup() as t:
            t.create_task(run_tasks())
            while (x := await queue.get()) is not None:
                yield x


async def fetch_bg(
    num: int,
    on_failure: Callable[[Exception], None] | None = None,
) -> AsyncIterable[BgData]:
    if num <= 0:
        return

    provider_name = config.ps_bg_provider
    if provider_name not in registered_bg_providers and not provider_name.startswith(
        ("http://", "https://")
    ):
        logger.warning(
            f"Unknown background provider `{config.ps_bg_provider}`, fallback to local",
        )
        async for x in local(num):
            yield x
        return

    yielded = 0
    failure: Exception | None = None
    try:
        provider = (
            _fetch_bg_from_url
            if provider_name.startswith(("http://", "https://"))
            else registered_bg_providers[provider_name]
        )
        args = (provider_name, num) if provider is _fetch_bg_from_url else (num,)
        async for x in provider(*args):
            yielded += 1
            yield x
    except Exception as exc:  # noqa: BLE001 - extension providers may raise anything
        failure = exc

    missing = max(0, num - yielded)
    if missing:
        failure = failure or BackgroundFetchError(
            f"background provider `{provider_name}` returned {yielded}/{num} images"
        )
        if on_failure:
            on_failure(failure)
        else:
            logger.warning(
                "Background provider %r failed (%s); using local backgrounds",
                provider_name,
                failure,
            )
        async for x in local(missing):
            yield x


def cache_bg(bg: BgBytesData):
    if not bg.data:
        return BgFileData(None, bg.mime)
    BG_PRELOAD_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = BG_PRELOAD_CACHE_DIR / f"{time.time_ns()}.{bg.mime.split('/')[-1]}"
    path.write_bytes(bg.data)
    return BgFileData(path, bg.mime)


def read_cached_bg_file(bg: BgFileData) -> BgBytesData | None:
    if not bg.path:
        return BgBytesData(None, bg.mime)
    with warning_suppress("Failed to read cached file"):
        data = bg.path.read_bytes()
        if bg.path.is_relative_to(BG_PRELOAD_CACHE_DIR):
            with warning_suppress("Failed to unlink cached file"):
                bg.path.unlink()
        return BgBytesData(data, bg.mime)
    return None


async def get_one_fallback() -> BgBytesData:
    with warning_suppress("Failed to get local bg file, fallback to none"):
        async for x in local(1):
            if bg := read_cached_bg_file(x):
                return bg
    logger.warning("Failed to read local bg file, fallback to none")
    return create_none_bg()


class BgPreloader:
    def __init__(self, preload_count: int):
        # if preload_count < 1:
        #     raise ValueError("preload_count must be greater than or equals 1")
        self.preload_count = preload_count
        self.background_queue = aio.Queue[BgData]()
        self.current_load_task_main: aio.Task | None = None
        self._stopping = False
        self._failure_count = 0
        self._next_retry_at = 0.0
        self.fire_tasks: set[aio.Task] = set()

    # we allow fetch_bg return less image than we require
    def _retry_delay(self) -> float:
        return max(0.0, self._next_retry_at - time.monotonic())

    def _record_failure(self, exc: Exception) -> None:
        self._failure_count += 1
        base = min(
            config.ps_bg_retry_max,
            config.ps_bg_retry_initial
            * (2 ** min(self._failure_count - 1, 30)),
        )
        jitter = random.uniform(
            -config.ps_bg_retry_jitter,
            config.ps_bg_retry_jitter,
        )
        delay = max(0.1, base * (1 + jitter))
        self._next_retry_at = time.monotonic() + delay
        # This is the only provider-failure log site, so a failed batch cannot
        # produce one message per image or spin cycle.
        logger.warning(
            "Background preload failed (%s); local fallback active, retrying in %.1fs",
            exc,
            delay,
        )

    async def preload_task(self, target_size: int):
        logger.debug(
            "Preload task started, target queue size=%s",
            target_size,
        )
        try:
            delay = self._retry_delay()
            if delay:
                await aio.sleep(delay)
            if self._stopping:
                return

            count = max(0, target_size - self.background_queue.qsize())
            failures: list[Exception] = []
            async for x in fetch_bg(count, failures.append):
                x = cache_bg(x) if isinstance(x, BgBytesData) else x
                await self.background_queue.put(x)

            if failures:
                self._record_failure(failures[0])
            else:
                self._failure_count = 0
                self._next_retry_at = 0.0
                logger.debug("Preload task finished")
        except aio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - keep the preload loop alive
            self._record_failure(exc)
        finally:
            if self.current_load_task_main is aio.current_task():
                self.current_load_task_main = None

    def start_preload(self, force: bool = False):
        if self._stopping:
            return
        target_size = max(self.preload_count, 1 if force else 0)
        if self.background_queue.qsize() >= target_size:
            logger.debug(
                "Current background queue size meets preload count, skip preload",
            )
            return
        if self.current_load_task_main and not self.current_load_task_main.done():
            return
        self.current_load_task_main = aio.create_task(
            self.preload_task(target_size),
            name="picstatus-background-preloader",
        )

    def set_defer_preload(self):
        self.start_preload()

    async def _get_on_fire(self) -> BgBytesData:
        self.start_preload(force=True)
        task = self.current_load_task_main
        # During backoff callers must not wait for the remote provider. Return
        # the local image immediately while the one supervised task sleeps.
        if self._retry_delay() > 0:
            return await get_one_fallback()
        try:
            if task:
                await aio.wait_for(aio.shield(task), timeout=15)
        except TimeoutError:
            logger.warning("Background preload timed out; using local background")

        if not self.background_queue.empty():
            bg = await self.background_queue.get()
            self.set_defer_preload()
            if (not isinstance(bg, BgFileData)) or (bg := read_cached_bg_file(bg)):
                return bg  # ty:ignore[invalid-return-type]

        logger.error("Unable to get an background image, falling back to local")
        return await get_one_fallback()

    async def get(self) -> BgBytesData:
        self.start_preload(force=True)

        while not self.background_queue.empty():
            bg = await self.background_queue.get()
            self.set_defer_preload()
            if (not isinstance(bg, BgFileData)) or (bg := read_cached_bg_file(bg)):
                return bg  # ty:ignore[invalid-return-type]

        # normally all items in queue should be valid
        # if they not, we should fetch
        return await self._get_on_fire()

    async def shutdown(self) -> None:
        self._stopping = True
        tasks = [
            task
            for task in (self.current_load_task_main, *self.fire_tasks)
            if task is not None and not task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await aio.gather(*tasks, return_exceptions=True)
        self.current_load_task_main = None
        self.fire_tasks.clear()


bg_preloader = BgPreloader(config.ps_bg_preload_count)

driver = get_driver()


@driver.on_shutdown
async def _():
    await bg_preloader.shutdown()
