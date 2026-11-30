import googleapiclient.discovery
from utils.info     import logger, MUSIC_folder, YT_COOKIES
from urllib.parse   import urlparse
import asyncio
import os
import re
import bs4
import time
import spotipy
from spotipy.oauth2 import SpotifyClientCredentials, SpotifyOAuth
import requests

import yt_dlp
from pytube import YouTube, Playlist
from pip._vendor import requests


def yt_proxy():
    """Proxy every YouTube download goes through (env YT_PROXY), or None.

    YouTube refuses the server's AWS IP, so downloads leave through a home PC
    that keeps a reverse SOCKS tunnel open (tools/yt_tunnel.ps1). Read at call
    time because .env is loaded after this module is imported.
    """
    return os.getenv('YT_PROXY') or None


async def yt_proxy_down():
    """True when YT_PROXY is set but nothing answers on it (the home PC is off)."""
    proxy = yt_proxy()
    if (not proxy):
        return False
    parsed = urlparse(proxy)
    writer = None
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(parsed.hostname, parsed.port or 1080), 3)
        if (not parsed.scheme.startswith('socks5')):
            return False
        # With ssh -R the server only relays the connection and the home PC answers
        # the SOCKS greeting, so this also catches a tunnel the server still listens
        # on after the PC went to sleep.
        writer.write(b'\x05\x01\x00')
        await writer.drain()
        return (await asyncio.wait_for(reader.readexactly(2), 3)) != b'\x05\x00'
    except (OSError, EOFError, asyncio.TimeoutError):
        return True
    finally:
        if (writer is not None):
            writer.close()


def ytdlp_options(**options):
    """yt-dlp options plus the YouTube proxy and cookies file when the server has them.

    The JavaScript runtime yt-dlp needs for YouTube (deno) comes from the
    yt-dlp[default,deno] dependency and is found in the venv automatically.
    """
    if (proxy := yt_proxy()):
        options['proxy'] = proxy
    if os.path.isfile(YT_COOKIES):
        options['cookiefile'] = YT_COOKIES
    return options


# grab the title of single video
def get_title(url):
    """Get  the title of a single video

    Args:
        url (str): The youtube url

    Returns:
        str: title of single video
    """
    ########## Pytube
    try:
        logger.info(f"[*] USing pytube ")
        return YouTube(url).title
    except Exception as e:
        logger.error(f"[*] Pytube faild to grab {url} title")


    ##########  googleapiclient
    for keynum in [1,2,3,4,5]:
        try:
            this_id = re.search('(?:youtube\.com\/(?:[^\/]+\/.+\/|(?:v|e(?:mbed)?)\/|.*[?&]v=)|youtu\.be\/)([^"&?\/\s]{11})', url, re.M|re.I).group(1)
            # print(f"[*] {this_id}")
            youtube = googleapiclient.discovery.build("youtube", "v3", developerKey = str(os.getenv(f'YOUTUBE_DEVELOPMENT_TOKEN{keynum}')))
            request = youtube.videos().list(
                part = "snippet",
                id = this_id)
            return request.execute()["items"][0]['snippet']['title']
        except Exception as e:
            logger.error(f"[*] keynum {keynum} failed")
    logger.info(f"[*] ALL keynum failed")




# grab the title and url of playlist
def grab_playlist(url,maxima_song = 25):
    """grab the title and url of playlist

    Args:
        url (str): the url of the playlist
        maxima_song (int, optional): the maxima song to grab. Defaults to 25.

    Returns:
        list[(str,str)]: A list of title and url
    """
    # logger.info(url)
    try:
        logger.info("[*] Grabbing playlist with yt-dlp")
        ydl_opts = ytdlp_options(
            extract_flat = 'in_playlist',
            skip_download = True,
            noplaylist = False,
            quiet = True,
            playlistend = maxima_song,
        )
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
        playlist_set = [
            (entry.get('title') or entry['id'], f"https://www.youtube.com/watch?v={entry['id']}")
            for entry in (info.get('entries') or [])
            if entry and entry.get('id')
        ][:maxima_song]
        if playlist_set:
            return playlist_set
        logger.error(f"[*] yt-dlp got an empty playlist from {url}")
    except Exception as e:
        logger.error(f"[*] yt-dlp faild to grab {url} yt playlist: {e}")

    try:
        logger.info("[*] Grabbing playlist with pytube")
        p = Playlist(url)
        count = 0
        playlist_set = []
        for item in p.videos:
            if (count>=maxima_song):
                break
            playlist_set.append(
                (item.title,item.watch_url)
                )
            time.sleep(0.01)
            count += 1
        if playlist_set:
            return playlist_set
    except Exception as e:
        logger.error(f"[*] Pytube faild to grab {url} yt playlist")

    for keynum in [1,2,3,4,5]:
        try:
            playlist_id = re.search("list=(.*?)(?:&|$)", url, re.M|re.I).group(1)
            youtube = googleapiclient.discovery.build("youtube", "v3", developerKey = str(os.getenv(f'YOUTUBE_DEVELOPMENT_TOKEN{keynum}')))
            request = youtube.playlistItems().list(
                part = "snippet",
                playlistId = playlist_id,
                maxResults = maxima_song
            )
            response = request.execute()
            playlist_items = []
            Total_number   = 0
            while request is not None:
                response = request.execute()
                playlist_items += response["items"]
                request = youtube.playlistItems().list_next(request, response)
                Total_number += 1
                if (Total_number == maxima_song):
                    break
            playlist_set = []
            for i in playlist_items:
                this_set = (
                    i['snippet']['title'],
                    f"https://www.youtube.com/watch?v={i['snippet']['resourceId']['videoId']}"
                    )
                playlist_set.append(this_set)
            return playlist_set
        except Exception as e:
            logger.error(f"[*] keynum {keynum} failed")

    logger.info(f"[*] ALL keynum failed")
    return []




async def grab_Lyrics_spotify(song_name):
    """Grab the Lyrics on the Spotify (abandoned)

    Args:
        song_name (str): song_name

    Returns:
        str: Lyrics
    """

    search_url = f"https://cse.google.com/cse?cx=partner-pub-9427451883938449%3Agd93bg-c1sx&q={song_name}#gsc.tab=0&gsc.q={song_name}&gsc.page=1"
    headers = {'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/92.0.4515.107 Safari/537.36'
    }

    logger.info("[*] Start Web grabing")
    session = AsyncHTMLSession()
    r =  await session.get(search_url)
    await r.html.arender(scrolldown = 4 , sleep = 0.1)
    logger.info("[*] Finish Web grabing")

    output = ""
    get_all_url = r.html.xpath("//a[@class='gs-title']")
    get_links = list(get_all_url)#[0]
    logger.info(f"[*] Found {len(get_links)} result")
    Found = False
    for each in get_links: 
        each_links = list(each.links)
        if (len(each_links) == 0): continue

        Lyrics_r  = requests.get(each_links[0],headers= headers).content
        soup      = bs4.BeautifulSoup(Lyrics_r,"lxml")

        find_ly   = soup.find_all("div",id="kanji")
        if (len(find_ly) !=0):
            Found = True
            output = output + "Song name : "+each.text + "\n"
            for i in find_ly:
                output = output + i.text.replace(" "," ").replace("Lyrics from Animelyrics.com","")
                output = output + "\n\n"
            break

        find_ly   = soup.find_all("td",class_="romaji")
        if (len(find_ly) !=0):
            Found = True
            output = output + "Song name : "+each.text + "\n\n\n"
            for i in find_ly:
                output = output + i.text.replace(" "," ").replace("Lyrics from Animelyrics.com","")
                output = output + "\n\n"
            break

    output = output + "Lyrics from Animelyrics.com\n"
    return Found, output

def youtubeSearch(keyword,useKeyword=True):

    for keynum in [1,2,3,4,5]:
        try:
            if (useKeyword):
                if (  os.path.isfile(os.path.join(MUSIC_folder,keyword))):
                    return (keyword,"")

            youtube = googleapiclient.discovery.build("youtube", "v3", developerKey = str(os.getenv(f'YOUTUBE_DEVELOPMENT_TOKEN{keynum}')))
            response = youtube.search().list(q=keyword,
                                            part="id,snippet",
                                            maxResults=1
                                            ).execute().get("items", [])
            # print(response)
            for record in response:
                if record["id"]["kind"] == "youtube#video":
                    title = record["snippet"]["title"]
                    youtube_id = record["id"]["videoId"]
                    youtube_url = f"https://www.youtube.com/watch?v={youtube_id}"
                    break
            if (useKeyword):
                return (keyword,youtube_url)
            else:
                return (title,youtube_url)
        except Exception as e:
            logger.error(f"[*] keynum {keynum} failed")
    logger.info(f"[*] ALL keynum failed")
    return None

def GrabSongListFromSpotify(url,start=0,end=100):
    # SpotifyOAuth(scope = "user-library-read") # SpotifyClientCredentials()
    auth_manager = SpotifyClientCredentials()
    sp = spotipy.Spotify(auth_manager=auth_manager)
    
    spId = url.split('/')[-1].split('?')[0]
    logger.info(f"Id: {spId}")

    if ("track" in url):
        results = sp.track(spId)
        # print(results['name'],results['artists'][0]['name'])
        return [youtubeSearch(results['name']+'-'+results['artists'][0]['name']),]

    if ("artist" in url):
        results = sp.artist_top_tracks(spId)
        output = []
        for eachItem in results['tracks'][start:end]:
            thisResult = youtubeSearch(eachItem['name']+'-'+eachItem['artists'][0]['name'])
            if (thisResult):
                output.append(thisResult)
            time.sleep(0.1)
        return output
    
    if ("album" in url):
        results = sp.album(spId)
        output = []
        for eachItem in results['tracks']['items'][start:end]:
            thisResult = youtubeSearch(eachItem['name']+'-'+eachItem['artists'][0]['name'])
            if (thisResult):
                output.append(thisResult)
            time.sleep(0.1)
        return output

    if ("playlist" in url):
        results = sp.playlist_tracks(f"{spId}")
        output = []
        for eachItem in results['items'][start:end]:
            thisResult = youtubeSearch(eachItem['track']['name']+'-'+eachItem['track']['artists'][0]['name'])
            if (thisResult):
                output.append(thisResult)
            time.sleep(0.1)
        return output

if __name__ == "__main__":
    pass

    # print(get_title('http://youtu.be/NLqAF9hrVbY'))
    # import asyncio
    # loop2 = asyncio.new_event_loop()
    # loop = asyncio.get_event_loop()
    # forecast = loop.run_until_complete(
    #     grab_Lyrics_spotify("在泥濘中綻放")
    #     )
    # print(forecast[1])