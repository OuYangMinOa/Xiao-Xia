import httpx
import asyncio
import os

from tqdm import tqdm
from urllib.parse import unquote, quote
import aiofiles

# --- Part 1: 通用、解耦的下載函式 ---

async def download_file(url: str, folder: str = ".", custom_filename: str = "", proxy: str = None):
    """
    從指定的 URL 非同步下載檔案，並顯示進度條。
    此函式已解耦，會自行建立 HTTP client。

    :param url: 要下載的檔案 URL
    :param folder: 要儲存檔案的資料夾
    :param custom_filename: (可選) 自訂檔名，如果為空則自動偵測
    :param proxy: (可選) 走這個代理下載，例如 socks5h://127.0.0.1:1080
    :raises: 下載失敗時會往外丟出例外，呼叫端才知道要走備用方案
    """
    bar = None
    tmp_path = None
    try:
        # 在函式內部建立 client，實現高內聚、低耦合
        async with httpx.AsyncClient(follow_redirects=True, timeout=60, proxy=proxy) as client:
            async with client.stream("GET", url) as res:
                res.raise_for_status()

                os.makedirs(folder, exist_ok=True)

                # 如果使用者提供自訂檔名，就使用它
                if custom_filename:
                    filename = custom_filename
                else:
                    # 智慧判斷檔名 (邏輯不變)
                    filename = ""
                    if "content-disposition" in res.headers:
                        disposition = res.headers['content-disposition']
                        filename_parts = [part for part in disposition.split(';') if 'filename' in part]
                        if filename_parts:
                            filename = filename_parts[0].split('=')[-1].strip(" \"'")
                            filename = unquote(filename, encoding='utf-8')

                    if not filename:
                        filename = os.path.basename(unquote(str(res.url).split('?')[0]))

                    if not filename:
                        filename = "downloaded_file.tmp"

                file_path = os.path.join(folder, filename)
                # 先寫到暫存檔，成功才改名，避免半途失敗留下殘檔被當成快取
                tmp_path  = file_path + ".tmpdl"
                total_size = int(res.headers.get("content-length", 0))

                bar = tqdm(desc=filename, total=total_size, unit="iB", unit_scale=True, unit_divisor=1024)

                async with aiofiles.open(tmp_path, "wb") as f:
                    async for data in res.aiter_bytes(chunk_size=1024):
                        await f.write(data)
                        bar.update(len(data))

                bar.close()
                bar = None
                os.replace(tmp_path, file_path)
                tmp_path = None
                print(f"\n下載完成！檔案已儲存至：{file_path}")
                return file_path

    except httpx.RequestError as e:
        print(f"\n下載時發生網路錯誤 ({url[:30]}...): {e}")
        raise
    except Exception as e:
        print(f"\n下載時發生未知錯誤 ({url[:30]}...): {e}")
        raise
    finally:
        if bar:
            bar.close()
        if tmp_path and os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


async def download_in_chunks(client: httpx.AsyncClient, url: str, file_path: str, total_size: int, chunk_bytes: int):
    """
    用 Range 請求分段下載。

    googlevideo 對沒帶 Range 的 GET 限速到約 30KB/s (3.5MB 的歌要將近兩分鐘)，
    帶 Range 的請求則是全速，所以一律分段要。

    :raises: 下載失敗時往外丟出例外，暫存檔會被清掉
    """
    tmp_path = file_path + ".tmpdl"
    written  = 0
    try:
        async with aiofiles.open(tmp_path, "wb") as f:
            while written < total_size:
                end = min(written + chunk_bytes, total_size) - 1
                async with client.stream("GET", url, headers={"Range": f"bytes={written}-{end}"}) as res:
                    res.raise_for_status()
                    if res.status_code != 206:
                        raise RuntimeError(f"伺服器沒有照 Range 回應 (HTTP {res.status_code})")
                    before = written
                    async for data in res.aiter_bytes(64 * 1024):
                        await f.write(data)
                        written += len(data)
                    if written == before:
                        raise RuntimeError(f"從第 {before} byte 之後拿不到資料")
        os.replace(tmp_path, file_path)
        tmp_path = None
        return file_path
    finally:
        if tmp_path and os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


# --- Part 2: 專門負責處理 YouTube 下載的類別 ---

class YouTubeDownloader:
    """
    透過 clipto.com 下載 YouTube 音訊。

    先用 /api/youtube 拿到 googlevideo 的純音訊直連再分段下載；
    拿不到的話改用 /api/youtube/mp3 讓 clipto 轉成 mp3。
    """
    API_URL = "https://www.clipto.com/api/youtube"
    CSV_URL = "https://www.clipto.com/api/csrf"

    # 小於這個大小的回應不可能是一首歌，多半是錯誤訊息
    MIN_AUDIO_BYTES = 32 * 1024
    # googlevideo 對太大的 Range 請求也會限速，跟 yt-dlp 一樣每段最多 10MB
    CHUNK_BYTES = 10 * 1024 * 1024

    def __init__(self, headers: dict = None, proxy: str = None):
        """
        :param proxy: (可選) clipto 和 googlevideo 都走這個代理；
                      YouTube 會擋 AWS 的 IP，所以伺服器上要經由家裡的電腦下載
        """
        self.headers = headers or {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
        }
        self.proxy = proxy
        # 在類別內部維護一個共用的 client，相當於 session 的作用
        self.client = httpx.AsyncClient(headers=self.headers, timeout=30, follow_redirects=True, proxy=proxy)

    async def __aenter__(self):
        # 讓這個類別可以被用在 async with 中，自動初始化 client
        await self.client.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        # 自動關閉 client
        await self.client.__aexit__(exc_type, exc_val, exc_tb)

    async def download_audio(self, yt_url: str, download_folder: str, filename: str):
        """下載 yt_url 的音訊到 download_folder/filename，兩種方式都失敗才丟出例外。"""
        try:
            return await self.download_direct(yt_url, download_folder, filename)
        except Exception as e:
            # httpx 的逾時例外沒有訊息文字，至少留下例外的種類
            direct_error = str(e) or type(e).__name__
            print(f"clipto 直連下載失敗，改用 mp3 轉檔: {direct_error}")
            try:
                return await self.download_mp3(yt_url, download_folder, filename)
            except Exception as e:
                raise RuntimeError(f"直連: {direct_error} / mp3: {str(e) or type(e).__name__}") from e

    async def fetch_audio_media(self, yt_url: str) -> dict:
        """從 clipto API 挑出位元率最高的音訊格式。"""
        res = await self.client.post(self.API_URL, json={"url": yt_url})
        res.raise_for_status()
        data : dict = res.json()
        if not data.get("success"):
            raise RuntimeError(f"clipto 回傳失敗: {data.get('error') or data.get('message') or str(data)[:200]}")

        medias = [m for m in data.get("medias") or [] if m.get("url")]
        # 純音訊 (opus / m4a) 優先，沒有的話才用有聲音的影片 (itag 18)
        candidates = ([m for m in medias if m.get("type") == "audio"]
                      or [m for m in medias if m.get("is_audio")])
        if not candidates:
            raise RuntimeError("clipto 回應中沒有音訊")
        return max(candidates, key=lambda m: m.get("bitrate") or 0)

    async def download_direct(self, yt_url: str, download_folder: str, filename: str):
        media = await self.fetch_audio_media(yt_url)
        total = int(media.get("contentLength") or 0)
        if (total < self.MIN_AUDIO_BYTES):
            raise RuntimeError(f"音訊大小不明或太小: {media.get('contentLength')}")

        os.makedirs(download_folder, exist_ok=True)
        file_path = os.path.join(download_folder, filename)
        print(f"正在下載 {media.get('label')} ({total} bytes): {yt_url}")
        await download_in_chunks(self.client, media["url"], file_path, total, self.CHUNK_BYTES)
        print(f"下載完成！檔案已儲存至：{file_path}")
        return file_path

    async def download_mp3(self, yt_url : str, download_folder : str, filename : str):
        csf_res = await self.client.get(self.CSV_URL)
        csf_token = csf_res.json().get('csrfToken', '')
        # yt_url 內可能含有 & (?v=xxx&list=...)，不編碼的話會被當成另一個查詢參數
        mp3_url = f"{self.API_URL}/mp3?url={quote(yt_url, safe='')}&csrfToken={csf_token}"
        print(f"正在下載 MP3 檔案: {mp3_url}")
        file_path = await download_file(mp3_url, folder=download_folder, custom_filename=filename, proxy=self.proxy)

        # download_file 沒丟例外不代表拿到的就是音檔，再確認一次
        if (not file_path) or (not os.path.isfile(file_path)):
            raise RuntimeError(f"下載後找不到檔案: {os.path.join(download_folder, filename)}")

        size = os.path.getsize(file_path)
        if (size < self.MIN_AUDIO_BYTES):
            # 太小的回應多半是 clipto 的錯誤訊息，留在 log 裡才查得到原因
            with open(file_path, "rb") as f:
                body = f.read(200).decode("utf-8", "replace")
            os.remove(file_path)
            raise RuntimeError(f"下載到的檔案只有 {size} bytes，不是有效的音訊: {body!r}")

        return file_path

# --- Part 3: 主執行區塊 ---

async def main():
    yt_url_to_download = "https://www.youtube.com/watch?v=JoLyKYBbYW4" # 換成你想下載的 YouTube 影片網址
    # 使用 async with 可以確保 client 被妥善關閉
    async with YouTubeDownloader() as downloader:
        await downloader.download_audio(yt_url=yt_url_to_download, download_folder="MyYouTubeMusic", filename = "test")

if __name__ == "__main__":
    asyncio.run(main())
