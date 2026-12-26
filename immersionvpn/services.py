"""Find out which streaming services accept an internet address.

This is unofficial. Each service is asked one small question that its own
website or player also asks, without an account, and the answer shows which
country it sees or whether it has recognised a VPN. That does not prove that a
video will play. Netflix needs more than one question; see netflix.py.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from . import netflix, web
from .netflix import BLOCKED, ERROR, FULL, ORIGINALS
from .storage import Settings
from .tunnel import Tunnel, TunnelError

# The right country, from a service that only says later if it accepts a VPN.
COUNTRY = "country"
WRONG_COUNTRY, UNCONFIRMED = "wrong_country", "unconfirmed"

Found = tuple[str, str]  # A status, and the country the service sees if it said so.


@dataclass(frozen=True)
class Answer:
    status: int
    place: str  # Where the visitor was sent, if anywhere.
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


@dataclass(frozen=True)
class Service:
    key: str
    name: str
    url: str = ""
    read: Callable[[Answer], Found] | None = None
    countries: frozenset[str] = frozenset()  # Where it is offered. Empty: in many places.
    names_country: bool = False
    headers: dict[str, str] = field(default_factory=dict)
    data: bytes | None = None
    enough: Callable[[bytearray], object] | None = None


def _country(pattern: str, text: str) -> str:
    found = re.search(pattern, text)
    return found[1].upper() if found else ""


def _choose(text: str, works: str, abroad: str, vpn: str = "") -> Found:
    """For services that give one of a few well-known answers."""
    if vpn and vpn in text:
        return BLOCKED, ""
    return (FULL if works in text else WRONG_COUNTRY if abroad in text else ERROR), ""


def _sees(pattern: str, status: str = COUNTRY) -> Callable[[Answer], Found]:
    """For services that tell visitors which country they are in."""
    def read(answer: Answer) -> Found:
        country = _country(pattern, answer.text)
        return (status if country else ERROR), country
    return read


def _contains(pattern: bytes) -> Callable[[bytearray], object]:
    return lambda body: re.search(pattern, body)


def _disney(answer: Answer) -> Found:
    country = _country(r'"countryCode":"(\w\w)"', answer.text)
    if country:
        return (FULL if '"inSupportedLocation":true' in answer.text else BLOCKED), country
    # Both are how it turns a recognised VPN away.
    refused = answer.status == 403 or "Forbidden location" in answer.text
    return (BLOCKED if refused else ERROR), ""


_TERRITORY = r'"currentTerritory":"(\w\w)"'


def _prime(answer: Answer) -> Found:
    country = _country(_TERRITORY, answer.text)
    return (COUNTRY if country else ERROR), country


def _abema(answer: Answer) -> Found:
    if "anonymous_ip" in answer.text:
        return BLOCKED, ""
    country = _country(r'"isoCountryCode":"(\w\w)"', answer.text)
    return (FULL if country else ERROR), country


def _unext(answer: Answer) -> Found:
    # 475 asks the visitor to sign in, so the country was accepted. 467 is "abroad".
    status = re.search(r'"resultStatus":(\d+)', answer.text)
    return {"200": FULL, "475": FULL, "467": WRONG_COUNTRY}.get(
        status[1] if status else "", ERROR), ""


def _dmm(answer: Answer) -> Found:
    # It also says "foreign" to VPNs inside Japan.
    return _choose(answer.text, "UNAUTHORIZED", "FOREIGN")


def _dazn(answer: Answer) -> Found:
    if answer.status == 403:
        return (BLOCKED if "VPN" in answer.text else ERROR), ""
    return (FULL if answer.status == 200 else ERROR), ""


def _arte(answer: Answer) -> Found:
    country = _country(r'"userCountryCode":"(\w\w)"', answer.text)
    return (FULL if '"restrictedArea":false' in answer.text else
            WRONG_COUNTRY if country else ERROR), country


def _canal(answer: Answer) -> Found:
    if "othercountry" in answer.place:
        return WRONG_COUNTRY, ""
    refused = answer.status == 403 and "Access Denied" in answer.text
    return (BLOCKED if refused else FULL if answer.status == 200 else ERROR), ""


def _cw(answer: Answer) -> Found:
    return {200: FULL, 452: WRONG_COUNTRY}.get(answer.status, ERROR), ""


def _fubo(answer: Answer) -> Found:
    return _choose(answer.text, '"network_allowed":true', "NO_SERVICE_IN_COUNTRY",
                   vpn='"network_allowed":false')


def _itvx(answer: Answer) -> Found:
    # Inside the UK the question, which names no programme, is simply not found.
    if answer.status == 404:
        return FULL, ""
    return _choose(answer.text, '"Playlist"', '"geoblock"', vpn='"vpn"')


def _ivi(answer: Answer) -> Found:
    country = _country(r'"country_code":"(\w\w)"', answer.text)
    if '"is_anonymous":true' in answer.text:
        return BLOCKED, country
    return (FULL if country else ERROR), country


def _molotov(answer: Answer) -> Found:
    if answer.status == 502:  # What it gives to addresses it distrusts, even in France.
        return BLOCKED, ""
    return _choose(answer.text, '"is_france":true', '"is_france":false')


def _nine(answer: Answer) -> Found:
    if "/login" in answer.place and answer.status in (200, 302):
        return FULL, ""
    return (WRONG_COUNTRY if "Geoblocked" in answer.text else ERROR), ""


def _rai(answer: Answer) -> Found:
    if "no_available" in answer.text:
        return WRONG_COUNTRY, ""
    return (FULL if "<Mediapolis>" in answer.text and "https://" in answer.text else ERROR), ""


def _sky(answer: Answer) -> Found:
    return _choose(answer.text, '"sources"', "CLIENT_GEO", vpn="anonymizing_proxy")


def _tver(answer: Answer) -> Found:
    return _choose(answer.text, '"project_id"', "GEO_RESTRICTED")


def _viu(answer: Answer) -> Found:
    if "no-service" in answer.place:
        return WRONG_COUNTRY, ""
    country = _country(r"/ott/(\w\w)(?:/|$)", answer.place)
    return (COUNTRY if country else ERROR), country


def _watcha(answer: Answer) -> Found:
    # It sends visitors to the language of the place they are in.
    if "/ko/" in answer.place:
        return COUNTRY, ""
    return (WRONG_COUNTRY if "/browse/" in answer.place else ERROR), ""


def _zdf(answer: Answer) -> Found:
    return {200: FULL, 403: WRONG_COUNTRY}.get(answer.status, ERROR), ""


def _unless_sent_to(place: str) -> Callable[[Answer], Found]:
    def read(answer: Answer) -> Found:
        if place in answer.place:
            return WRONG_COUNTRY, ""
        return (FULL if answer.status == 200 else ERROR), ""
    return read


_JSON = {"Content-Type": "application/json"}


def _in(*codes: str) -> frozenset[str]:
    return frozenset(codes)


_JAPAN, _KOREA, _RUSSIA, _TAIWAN = _in("JP"), _in("KR"), _in("RU"), _in("TW")
_USA, _UK, _CANADA, _AUSTRALIA = _in("US"), _in("GB"), _in("CA"), _in("AU")
_GERMANY, _FRANCE, _VIETNAM, _INDIA = _in("DE"), _in("FR"), _in("VN"), _in("IN")

NETFLIX = Service("netflix", "Netflix", names_country=True)
DISNEY = Service(
    "disney", "Disney+", "https://disney.api.edge.bamgrid.com/graph/v1/device/graphql", _disney,
    names_country=True,
    # The public key of Disney's website, the same for every visitor.
    headers={**_JSON, "Authorization": "ZGlzbmV5JmJyb3dzZXImMS4wLjA."
                                       "Cu56AgSfBTDag5NiRA81oLHkDZfu5L3CKadnefEAY84"},
    data=json.dumps({
        "query": "mutation registerDevice($input: RegisterDeviceInput!) { registerDevice("
                 "registerDevice: $input) { grant { grantType assertion } } }",
        "variables": {"input": {
            "deviceFamily": "browser", "applicationRuntime": "chrome", "deviceProfile": "windows",
            "deviceLanguage": "en", "attributes": {
                "osDeviceIds": [], "manufacturer": "microsoft", "model": None,
                "operatingSystem": "windows", "operatingSystemVersion": "10.0",
                "browserName": "chrome", "browserVersion": "131.0.0"}}},
    }).encode())
PRIME = Service(
    "prime", "Prime Video", "https://www.primevideo.com/offers/nonprimehomepage", _prime,
    names_country=True, enough=lambda body: re.search(_TERRITORY.encode(), body))

MAJOR = (NETFLIX, DISNEY, PRIME)

# U-NEXT answers only questions worded exactly like those of its own website.
_UNEXT_QUERY = """\
query cosmo_getPlaylistUrl(
  $code: String
  $playMode: String
  $bitrateLow: Int
  $bitrateHigh: Int
  $validationOnly: Boolean
) {
  webfront_playlistUrl(
    code: $code
    playMode: $playMode
    bitrateLow: $bitrateLow
    bitrateHigh: $bitrateHigh
    validationOnly: $validationOnly
  ) {
    subTitle
    playToken
    playTokenHash
    beaconSpan
    result {
      errorCode
      errorMessage
      __typename
    }
    resultStatus
    licenseExpireDate
    urlInfo {
      code
      startPoint
      resumePoint
      endPoint
      endrollStartPosition
      holderId
      saleTypeCode
      sceneSearchList {
        IMS_AD1
        IMS_L
        IMS_M
        IMS_S
        __typename
      }
      movieProfile {
        cdnId
        type
        playlistUrl
        movieAudioList {
          audioType
          __typename
        }
        licenseUrlList {
          type
          licenseUrl
          __typename
        }
        __typename
      }
      umcContentId
      movieSecurityLevelCode
      captionFlg
      dubFlg
      commodityCode
      movieAudioList {
        audioType
        __typename
      }
      moviePartsPositionList {
        type
        fromSeconds
        endSeconds
        hasRemainingPart
        __typename
      }
      __typename
    }
    __typename
  }
}"""

# The key is public: Sky's website gives it to every visitor.
_SKY_KEY = (
    "BCpkADawqM0OXCLe4eIkpyuir8Ssf3kIQAM62a1KMa4-1_vTOWQIxoHHD4-oL-dPmlp-rLoS-WIAcaAMKuZVMR57QY"
    "4uLAmP4Ov3V416hHbqr0GNNtzVXamJ6d4-rA3Xi98W-8wtypdEyjGEZNepUCt3D7UdMthbsG-Ean3V4cafT4nZX03s"
    "t5HlyK1chp51SfA-vKcAOhHZ4_Oa9TTN61tEH6YqML9PWGyKrbuN5myICcGsFzP3R2aOF8c5rPCHT2ZAiG7MoavHx8"
    "WMjhfB0QdBr2fphX24CSpUKlcjEnQJnBiA1AdLg9iyReWrAdQylX4Eyhw5OwKiCGJznfgY6BDtbUmeq1I9r9RfmhP5"
    "bfxVGjILSEFZgXbMqGOvYdrdare0aW2fTCxeHdHt0vyKOWTC6CS1lrGJF2sFPKn1T1csjVR8s4MODqCBY1PTbHY4A9"
    "aZ-2MDJUVJDkOK52hGej6aXE5b9N9_xOT2B9wbXL1B1ZB4JLjeAdBuVtaUOJ44N0aCd8Ns0o02E1APxucQqrjnEoci"
    "LFNB0Bobe1nkGt3PS74IQcs-eBvWYSpolldMH6TKLu8JqgdnM4WIp3FZtTWJRADgAmvF9tVDUG9pcJoRx_CZ4im-rn"
    "-AzN3FeOQrM4rTlU3Q8YhSmyEIoxYYqsFDwbFlhsAcvqQkgaElYtuciCL5i3U8N4W9rIhPhQJzsPafmLdWxBP_FXic"
    "yek25GHFdQzCiT8nf1o860Jv2cHQ4xUNcnP-9blIkLy9JmuB2RgUXOHzWsrLGGW6hq9wLUtqwEoxcEAAcNJgmoC0k8"
    "HE-Ga-NHXng6EFWnqiOg_mZ_MDd7gmHrrKLkQV")

# What each of these really answers, at home and abroad, was seen through servers
# in those countries. README.md lists the few for which "at home" was not.
LOCAL = (
    # Japan
    Service("abema", "ABEMA", "https://api.abema.io/v1/ip/check?device=android", _abema,
            _JAPAN, names_country=True),
    Service("dmm", "DMM TV", "https://api.beacon.dmm.com/v1/streaming/start", _dmm, _JAPAN,
            headers=_JSON, data=json.dumps({
                "player_name": "dmmtv_browser", "player_version": "0.0.0",
                "content_type_detail": "VOD_SVOD", "content_id": "11uvjcm4fw2wdu7drtd1epnvz",
                "purchase_product_id": None}).encode()),
    Service("fod", "FOD", "https://geocontrol1.stream.ne.jp/fod-geo/check.xml",
            lambda a: _choose(a.text, 'TYPE="true"', 'TYPE="false"'), _JAPAN),
    Service("lemino", "Lemino", "https://if.lemino.docomo.ne.jp/v1/user/delivery/watch/ready",
            # The empty question is either misunderstood, in Japan, or not even read.
            lambda a: _choose(a.text, "WEBW300100", "WEBW100100"), _JAPAN,
            headers=_JSON, data=b"{}"),
    Service("radiko", "radiko", "https://radiko.jp/area",
            lambda a: _choose(a.text, 'class="JP', 'class="OUT"'), _JAPAN),
    Service("telasa", "TELASA",
            "https://api-videopass-anon.kddi-video.com/v1/playback/system_status",
            lambda a: _choose(a.text, '"type":"OK"', "IPLocationNotAllowed"), _JAPAN,
            headers={"X-Device-ID": "d36f8e6b-e344-4f5e-9a55-90aeb3403799"}),
    Service("unext", "U-NEXT", "https://cc.unext.jp/", _unext, _JAPAN,
            headers={**_JSON, "Origin": "https://video.unext.jp"}, data=json.dumps({
                "operationName": "cosmo_getPlaylistUrl", "query": _UNEXT_QUERY, "variables": {
                    "code": "ED00479780", "playMode": "dub", "bitrateLow": 192,
                    "bitrateHigh": None, "validationOnly": True}}).encode()),
    Service("danime", "d Anime Store", "https://animestore.docomo.ne.jp/animestore/reg_pc",
            lambda a: (FULL if "/animestore/auth" in a.place else
                       WRONG_COUNTRY if "overseas_warn" in a.text + a.place else ERROR, ""),
            _JAPAN),
    Service("tver", "TVer", "https://playback.api.streaks.jp/v1/projects/tver-simul-ntv/medias/"
            "ref:simul-ntv", _tver, _JAPAN,
            headers={"Origin": "https://tver.jp", "Referer": "https://tver.jp/"}),
    # Korea
    Service("kbs", "KBS", "https://cfpwwwapi.kbs.co.kr/api/v1/landing/live/channel_code/11",
            lambda a: _choose(a.text, '"service_url":"https', '"service_url":""'), _KOREA),
    Service("mbc", "MBC", "https://mediaapi.imbc.com/Player/OnAirURLUtil?type=PC",
            lambda a: _choose(a.text, '"MediaURL":"https', "GEO Block"), _KOREA,
            headers={"Referer": "https://onair.imbc.com/"}),
    Service("sbs", "SBS", "https://apis.sbs.co.kr/play-api/1.0/onair/channel/S01"
            "?v_type=2&platform=pcweb&protocol=hls&ssl=Y",
            lambda a: _choose(a.text, '"overseas_yn":"Y"', '"overseas_yn":"N"'), _KOREA),
    Service("tving", "TVING", "https://www.tving.com/", lambda a: _choose(
            a.text, '"provisionRes":{"region":"KR"', '"provisioningErrorCode":"6001"'), _KOREA,
            enough=_contains(rb'"provisionRes":\{"region"|"provisioningErrorCode":"\d')),
    Service("watcha", "Watcha", "https://watcha.com/", _watcha, _KOREA, enough=len),
    # Russia
    Service("amediateka", "Amediateka", "https://www.amediateka.ru/",
            _unless_sent_to("/unavailable"), _RUSSIA, enough=len),
    Service("onetv", "Channel One", "https://stream.1tv.ru/api/playlist/1tvch-v1_as_array.json",
            _sees(r'"country":"(\w\w)"'), _RUSSIA, names_country=True),
    Service("ivi", "ivi", "https://api.ivi.ru/mobileapi/geocheck/whoami/v6/?app_version=870",
            _ivi, _RUSSIA, names_country=True),
    Service("wink", "Wink", "https://wink.ru/", _unless_sent_to("block.wink.ru"), _RUSSIA,
            enough=len),
    # United States
    Service("cw", "The CW", "https://www.cwtv.com/", _cw, _USA, enough=len),
    Service("fubo", "Fubo", "https://api.fubo.tv/v3/location", _fubo, _USA,
            headers={"Origin": "https://www.fubo.tv"}),
    Service("nbc", "NBC", "https://geolocation.digitalsvc.apps.nbcuni.com/geolocation/live/nbc",
            lambda a: _choose(a.text, '"restricted":false', '"restricted":true'), _USA,
            headers={**_JSON, "Accept": "application/media.geo-v2+json", "app_session_id": "1"},
            data=b'{"adobeMvpdId":null,"serviceZip":null,"device":"web"}'),
    Service("paramount", "Paramount+", "https://www.paramountplus.com/",
            _unless_sent_to("/intl"), _USA, enough=len),
    Service("peacock", "Peacock", "https://www.peacocktv.com/", _unless_sent_to("/unavailable"),
            _USA, enough=len),
    Service("pluto", "Pluto TV", "https://pluto.tv/", _unless_sent_to("/intl"), _USA, enough=len),
    # United Kingdom
    Service("iplayer", "BBC iPlayer",
            "https://open.live.bbc.co.uk/mediaselector/6/select/version/2.0/mediaset/pc/vpid/"
            "bbc_one_london/format/json", lambda a: _choose(a.text, '"media"', "geolocation"), _UK),
    Service("itvx", "ITVX", "https://simulcast.itv.com/playlist/itvonline/ITV", _itvx, _UK),
    # Canada
    Service("cbc", "CBC Gem", "https://www.cbc.ca/g/stats/js/cbc-stats-top.js",
            _sees(r'"country":"([A-Z]{2})"'), _CANADA, names_country=True,
            enough=lambda body: body.find(b'"country":"', max(0, len(body) - 70_000)) > 0
            and re.search(rb'"country":"[A-Z]{2}"', body)),
    Service("icitele", "ICI Télé", "https://services.radio-canada.ca/media/validation/v2/"
            "?appCode=medianetlive&connectionType=hd&deviceType=ipad&idMedia=cbft"
            "&multibitrate=true&output=json&tech=hls",
            lambda a: _choose(a.text, "/cancb", "/xcancb"), _CANADA),
    # Australia
    Service("nine", "9Now", "https://login.nine.com.au/", _nine, _AUSTRALIA),
    Service("ten", "Network 10", "https://e410fasadvz.global.ssl.fastly.net/geo",
            lambda a: _choose(a.text, '"allow": true', '"allow": false'), _AUSTRALIA),
    Service("seven", "7plus", "https://market-cdn.swm.digital/v1/market/ip/?apikey=web",
            lambda a: _choose(a.text, '"postcode"', "Australia only"), _AUSTRALIA),
    Service("iview", "ABC iview", "https://api.iview.abc.net.au/v2/show/abc-kids-live-stream/video/"
            "LS1604H001S00?embed=highlightVideo,selectedSeries",
            lambda a: _choose(a.text, '"playable":true', '"playable":false'), _AUSTRALIA),
    Service("sbsau", "SBS On Demand", "https://www.sbs.com.au/api/v3/network?context=odwebsite",
            _sees(r'"country_code":"(\w\w)"'), _AUSTRALIA, names_country=True),
    # Germany, Switzerland, France
    Service("skyde", "Sky", "https://edge.api.brightcove.com/playback/v1/accounts/1050888051001/"
            "videos/6247131490001", _sky, _GERMANY,
            headers={"Accept": f"application/json;pk={_SKY_KEY}", "Origin": "https://www.sky.de"}),
    Service("zdf", "ZDF", "https://ssl.zdf.de/geo/de/geo.txt", _zdf, _GERMANY),
    Service("canal", "Canal+", "https://boutique-tunnel.canalplus.com/", _canal, _FRANCE),
    Service("francetv", "France.tv", "https://geo-info.ftven.fr/ws/edgescape.json",
            _sees(r'"country_code":"(\w\w)"'), _FRANCE, names_country=True),
    Service("molotov", "Molotov", "https://fapi.molotov.tv/v1/open-europe/is-france", _molotov,
            _FRANCE),
    Service("tf1", "TF1+", "https://mediainfo.tf1.fr/mediainfocombo/L_TF1"
            "?context=MYTF1&pver=5010000", _sees(r'"country":"(\w\w)"'), _FRANCE,
            names_country=True),
    # Spain, Italy
    Service("rtve", "RTVE Play", "https://api.rtve.es/api/videos/1688877.json",
            _sees(r'"country":"(\w\w)"'), _in("ES"), names_country=True),
    Service("rai", "RaiPlay", "https://mediapolis.rai.it/relinker/relinkerServlet.htm"
            "?cont=2606803&output=64", _rai, _in("IT")),
    # Elsewhere in Asia
    Service("vieon", "VieON", "https://api.vieon.vn/backend/cm/v5/geo-check?platform=web",
            _sees(r'"geo_country":"(\w\w)"', FULL), _VIETNAM, names_country=True),
    Service("galaxy", "Galaxy Play", "https://api.glxplay.io/account/device/new",
            # Inside Vietnam the incomplete question is merely not found.
            lambda a: _choose(a.text, '"statusCode":404', "not available in your region"),
            _VIETNAM),
    Service("monomax", "Monomax", "https://www.monomax.me/",
            _sees(r'data-country-code="(\w\w)"'), _in("TH"), names_country=True,
            enough=_contains(rb'data-country-code="\w\w"')),
    Service("hami", "Hami Video",
            "https://hamivideo.hinet.net/api/play.do?id=OTT_VOD_0000249064&freeProduct=1",
            lambda a: _choose(a.text, "06001-107", "06001-106"), _TAIWAN),
    Service("kktv", "KKTV", "https://api.kktv.me/v3/ipcheck",
            lambda a: _choose(a.text, '"is_allowed":true', '"is_allowed":false'), _TAIWAN),
    Service("viutv", "ViuTV", "https://api.viu.now.com/p8/3/getLiveURL",
            lambda a: _choose(a.text, '"drmToken"', "GEO_CHECK_FAIL"), _in("HK"), headers=_JSON,
            data=b'{"callerReferenceNo":"20210726112323","contentId":"099","contentType":"Channel",'
                 b'"channelno":"099","mode":"prod","deviceId":"29b3cb117a635d5b56",'
                 b'"deviceType":"ANDROID_WEB"}'),
    Service("sonyliv", "SonyLIV", "https://apiv2.sonyliv.com/AGL/1.4/A/ENG/WEB/ALL/USER/ULD",
            lambda a: (WRONG_COUNTRY, "") if "Geoblocked" in a.text
            else _sees(r'"country_code": ?"(\w\w)"')(a), _INDIA, names_country=True),
    Service("zee5", "ZEE5", "https://xtra.zee5.com/country", _sees(r'"country_code":"(\w\w)"'),
            _INDIA, names_country=True),
    # Several countries
    Service("arte", "ARTE", "https://api.arte.tv/api/player/v2/config/fr/LIVE", _arte,
            _in("DE", "FR"), names_country=True),
    Service("dazn", "DAZN", "https://www.dazn.com/", _dazn,
            _in("JP", "US", "GB", "CA", "DE", "AT", "CH", "IT", "ES", "PT", "FR", "BE"),
            enough=lambda body: len(body) > 4000),
    Service("rakuten", "Rakuten TV", "https://gizmo.rakuten.tv/v3/me/start?device_identifier=web"
            "&device_stream_audio_quality=2.0&device_stream_hdr_type=NONE"
            "&device_stream_video_quality=FHD",
            lambda a: _choose(a.text, "streaming_drm_types", "forbidden_market", "forbidden_vpn"),
            _in("ES", "IT", "FR", "DE", "AT", "CH", "GB", "IE", "PT", "NL", "BE", "PL", "SE",
                "DK", "NO", "FI"),
            headers={**_JSON, "Origin": "https://www.rakuten.tv"}, data=json.dumps({
                "device_identifier": "web", "device_metadata": {
                    "app_version": "v5.5.22", "audio_quality": "2.0", "brand": "chrome",
                    "firmware": "XX.XX.XX", "hdr": False, "model": "GENERIC", "os": "Windows 10",
                    "sdk": "112.0.0", "serial_number": "not implemented", "trusted_uid": False,
                    "uid": "00000000-0000-4000-8000-000000000000", "year": 1970}}).encode()),
    Service("viu", "Viu", "https://www.viu.com/", _viu,
            _in("HK", "TH", "SG", "MY", "ID", "PH"), names_country=True, enough=len),
)
ALL = {service.key: service for service in (*MAJOR, *LOCAL)}

# Where to watch, for the buttons that open a service once connected.
SITES = {
    "netflix": "www.netflix.com", "disney": "www.disneyplus.com", "prime": "www.primevideo.com",
    "abema": "abema.tv", "dmm": "tv.dmm.com/vod/", "fod": "fod.fujitv.co.jp",
    "lemino": "lemino.docomo.ne.jp", "radiko": "radiko.jp", "telasa": "www.telasa.jp",
    "unext": "video.unext.jp", "danime": "animestore.docomo.ne.jp/animestore/", "tver": "tver.jp",
    "kbs": "onair.kbs.co.kr", "mbc": "onair.imbc.com", "sbs": "www.sbs.co.kr/live",
    "tving": "www.tving.com", "watcha": "watcha.com", "amediateka": "www.amediateka.ru",
    "onetv": "www.1tv.ru/live", "ivi": "www.ivi.ru", "wink": "wink.ru", "cw": "www.cwtv.com",
    "fubo": "www.fubo.tv", "nbc": "www.nbc.com", "paramount": "www.paramountplus.com",
    "peacock": "www.peacocktv.com", "pluto": "pluto.tv", "iplayer": "www.bbc.co.uk/iplayer",
    "itvx": "www.itv.com", "cbc": "gem.cbc.ca", "icitele": "ici.radio-canada.ca/tele",
    "nine": "www.9now.com.au", "ten": "10.com.au", "seven": "7plus.com.au",
    "iview": "iview.abc.net.au", "sbsau": "www.sbs.com.au/ondemand", "skyde": "sport.sky.de",
    "zdf": "www.zdf.de", "canal": "www.canalplus.com", "francetv": "www.france.tv",
    "molotov": "www.molotov.tv", "tf1": "www.tf1.fr", "rtve": "www.rtve.es/play/",
    "rai": "www.raiplay.it", "vieon": "vieon.vn", "galaxy": "galaxyplay.vn",
    "monomax": "www.monomax.me", "hami": "hamivideo.hinet.net",
    "kktv": "www.kktv.me", "viutv": "viu.tv", "sonyliv": "www.sonyliv.com",
    "zee5": "www.zee5.com", "arte": "www.arte.tv", "dazn": "www.dazn.com",
    "rakuten": "www.rakuten.tv", "viu": "www.viu.com",
}


def offered_in(service: Service, country: str) -> bool:
    return not service.countries or country.upper() in service.countries


def shown(settings: Settings) -> list[Service]:
    """Services the user can tick on the main screen, and that have a column in the advanced view."""
    return [s for s in ALL.values() if s.key not in settings.removed_services
            if s in MAJOR or s.key in settings.extra_services]


def wanted(settings: Settings) -> list[Service]:
    """Services a good server should work with."""
    return [s for s in shown(settings) if s.key in settings.services]


def by_country() -> list[tuple[frozenset[str], list[Service]]]:
    """The local services in groups: one for each country, and last those of several."""
    groups: dict[frozenset[str], list[Service]] = {}
    shared = [service for service in LOCAL if len(service.countries) > 1]
    for service in LOCAL:
        if service not in shared:
            groups.setdefault(service.countries, []).append(service)
    if shared:
        groups[frozenset().union(*(service.countries for service in shared))] = shared
    return list(groups.items())


def local_to(country: str) -> list[Service]:
    return [service for service in LOCAL if country.upper() in service.countries]


def verdict(service: Service, found: Iterable[str] | None, expected_country: str) -> str:
    """Combine an answer with the country the server should be in. Empty if not tested."""
    if not found:
        return ""
    status, region = found
    if not service.names_country or status not in (FULL, ORIGINALS, COUNTRY):
        return status
    if not region or not expected_country:
        return UNCONFIRMED
    return status if region.upper() == expected_country.upper() else WRONG_COUNTRY


def works(service: Service, found: Iterable[str] | None, expected_country: str) -> bool:
    return verdict(service, found, expected_country) in (FULL, COUNTRY)


async def ask_through(tunnel: Tunnel, service: Service) -> Found:
    """Ask a service from a server we are logged in to. Not for Netflix."""
    parts = urlsplit(service.url)
    path = parts._replace(scheme="", netloc="").geturl()
    for _ in range(2):
        try:
            connection = await tunnel.open(parts.hostname)
            try:
                page = await connection.get(
                    path, {**netflix.BROWSER, **service.headers}, service.enough, service.data)
            finally:
                connection.close()
        except TunnelError:
            continue
        found = service.read(Answer(page.status, page.headers.get("location", ""), page.body))
        if found[0] != ERROR:
            return found
    return ERROR, ""


def ask(service: Service) -> Found:
    """Ask a service over the computer's current internet connection."""
    if service is NETFLIX:
        result = netflix.check()
        return result.status, result.region
    try:
        page = web.get(service.url, {**netflix.BROWSER, **service.headers},
                       enough=service.enough, data=service.data)
    except web.WebError:
        return ERROR, ""
    return service.read(Answer(page.status, page.url, page.body))


def ask_all(services: Iterable[Service]) -> dict[str, Found]:
    services = list(services)
    if not services:
        return {}
    with ThreadPoolExecutor(len(services)) as pool:
        return dict(zip((service.key for service in services), pool.map(ask, services)))
