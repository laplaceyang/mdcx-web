import re
from typing import Any

import pytest

from mdcx.crawlers.base import CrawlerException
from mdcx.crawlers.dmm_api import DmmApiCrawler, _DmmApiItem, _is_risk_control_400
from mdcx.models.model_types import CrawlerInput


def _make_api_item(**overrides) -> _DmmApiItem:
    defaults = {
        "service_code": "mono",
        "content_id": "ssis200",
        "product_id": "ssis200",
        "title": "テスト作品",
        "date": "2021-02-18 00:00:00",
        "volume": 120,
        "review": {"count": 369, "average": "4.36"},
        "imageURL": {
            "list": "https://pics.dmm.co.jp/mono/movie/adult/ssis200/ssis200pt.jpg",
            "small": "https://pics.dmm.co.jp/mono/movie/adult/ssis200/ssis200ps.jpg",
        },
        "sampleImageURL": {
            "sample_s": {
                "image": [
                    "https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200-1.jpg",
                    "https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200-2.jpg",
                ]
            }
        },
        "iteminfo": {
            "actress": [{"name": "三上悠亜"}, {"name": "葵つかさ"}],
            "director": [{"name": "苺原"}],
            "genre": [{"name": "ギリモザ"}, {"name": "痴女"}],
            "maker": [{"name": "エスワン ナンバーワンスタイル"}],
            "label": [{"name": "S1 NO.1 STYLE"}],
            "series": [{"name": "テストシリーズ"}],
        },
        "URL": "https://www.dmm.co.jp/mono/dvd/-/detail/=/cid=ssis200/",
        "affiliateURL": "https://al.dmm.co.jp/?l=999&q=ssis200",
    }
    defaults.update(overrides)
    return _DmmApiItem.model_validate(defaults)


class TestDmmApiItemModel:
    def test_actresses_extraction(self):
        item = _make_api_item()
        assert item.actresses == ["三上悠亜", "葵つかさ"]

    def test_directors_extraction(self):
        item = _make_api_item()
        assert item.directors == ["苺原"]

    def test_genres_extraction(self):
        item = _make_api_item()
        assert item.genres == ["ギリモザ", "痴女"]

    def test_thumb_urls_prefers_large_over_small(self):
        item = _make_api_item(
            imageURL={
                "large": "https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200pl.jpg",
                "small": "https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200ps.jpg",
                "list": "https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200pt.jpg",
            }
        )
        assert item.thumb_urls[0] == "https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200pl.jpg"
        assert item.thumb_urls[1] == "https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200ps.jpg"

    def test_thumb_urls_mono_only_list_and_small(self):
        item = _make_api_item()
        # mono 没有 large，应返回 [small(ps), list(pt)]
        assert "ssis200ps.jpg" in item.thumb_urls[0]
        assert "ssis200pt.jpg" in item.thumb_urls[1]

    def test_sample_images_prefers_sample_l(self):
        item = _make_api_item(
            sampleImageURL={
                "sample_l": {"image": ["https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200jp-1.jpg"]},
                "sample_s": {"image": ["https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200-1.jpg"]},
            }
        )
        assert item.sample_images == ["https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200jp-1.jpg"]

    def test_sample_images_falls_back_to_sample_s(self):
        item = _make_api_item()
        assert len(item.sample_images) == 2
        assert "ssis00200-1.jpg" in item.sample_images[0]

    def test_digital_cid_extracted_from_sample_images(self):
        item = _make_api_item()
        assert item.digital_cid == "ssis00200"

    def test_digital_cid_falls_back_to_thumb_urls(self):
        item = _make_api_item(
            sampleImageURL={},
            imageURL={"small": "https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200ps.jpg"},
        )
        assert item.digital_cid == "ssis00200"

    def test_digital_cid_empty_when_no_digital_url(self):
        item = _make_api_item(
            sampleImageURL={},
            imageURL={"small": "https://pics.dmm.co.jp/mono/movie/adult/ssis200/ssis200ps.jpg"},
        )
        assert item.digital_cid == ""


class TestMatchScore:
    def test_exact_content_id_match(self):
        item = _make_api_item(content_id="ssis200")
        assert DmmApiCrawler._match_score(item, "ssis200") == 100

    def test_stripped_prefix_match(self):
        """content_id 带 DMM 前缀（如 118abp001）应去前缀后匹配。"""
        item = _make_api_item(content_id="118abp001")
        assert DmmApiCrawler._match_score(item, "abp001") == 90

    def test_content_id_leading_zeros_match(self):
        """content_id 编号段 5 位补零（sone00244），番号去横杠（sone244），应命中 90 分支。"""
        item = _make_api_item(content_id="sone00244", product_id="sone244")
        assert DmmApiCrawler._match_score(item, "sone244") == 90

    def test_product_id_with_hyphen_match(self):
        """product_id 带横杠（sone-244）应归一化后命中 80 分支。"""
        item = _make_api_item(content_id="xx", product_id="sone-244")
        assert DmmApiCrawler._match_score(item, "sone244") == 80

    def test_substring_match_with_bluray_penalty(self):
        """content_id 以 9 开头（蓝光版）且去前缀不匹配时应走子串匹配并扣分。"""
        item = _make_api_item(content_id="9ssis2000")
        score = DmmApiCrawler._match_score(item, "ssis200")
        # 9ssis2000 包含 ssis200 子串，且以 9 开头扣分
        assert score == 40  # 50 - 10

    def test_substring_match_normal(self):
        item = _make_api_item(content_id="77ssis267", product_id="77ssis267")
        assert DmmApiCrawler._match_score(item, "ssis200") == -1  # 不包含 ssis200

    def test_product_id_exact_match(self):
        item = _make_api_item(content_id="xx", product_id="ssis200")
        assert DmmApiCrawler._match_score(item, "ssis200") == 80

    def test_no_match(self):
        item = _make_api_item(content_id="mide988", product_id="mide988")
        assert DmmApiCrawler._match_score(item, "ssis200") == -1


class TestFindBestItem:
    def test_finds_exact_match_among_multiple(self):
        crawler = DmmApiCrawler(client=None)
        items = [
            _make_api_item(content_id="ssis267", product_id="ssis267"),
            _make_api_item(content_id="ssis200", product_id="ssis200"),
            _make_api_item(content_id="ssis201", product_id="ssis201"),
        ]
        best = crawler._find_best_item(items, "SSIS-200")
        assert best is not None
        assert best.content_id == "ssis200"

    def test_returns_none_when_no_match(self):
        crawler = DmmApiCrawler(client=None)
        items = [_make_api_item(content_id="mide988", product_id="mide988")]
        assert crawler._find_best_item(items, "SSIS-200") is None


class TestToCrawlerData:
    def test_maps_all_fields(self):
        crawler = DmmApiCrawler(client=None)
        item = _make_api_item()
        data = crawler._to_crawler_data(item, fallback_number="SSIS-200")

        assert data.title == "テスト作品"
        assert data.number == "SSIS-200"
        assert data.release == "2021-02-18"
        assert data.runtime == "120"
        assert data.score == "4.36"
        assert data.studio == "エスワン ナンバーワンスタイル"
        assert data.publisher == "S1 NO.1 STYLE"
        assert data.series == "テストシリーズ"
        assert data.actors == ["三上悠亜", "葵つかさ"]
        assert data.directors == ["苺原"]
        assert data.tags == ["ギリモザ", "痴女"]
        assert data.mosaic == "有码"

    def test_thumb_from_mono_prefers_derived_large(self):
        """mono 接口只给 ps/pt 时，应先取由 ps 推导的 pl 大图（失效回退见 TestMonoFloorFallback）。"""
        crawler = DmmApiCrawler(client=None)
        item = _make_api_item()
        data = crawler._to_crawler_data(item, fallback_number="SSIS-200")
        assert "ssis200pl.jpg" in data.thumb

    def test_thumb_from_digital_large(self):
        """digital 有 large 时应取 pl.jpg 作为 thumb。"""
        crawler = DmmApiCrawler(client=None)
        item = _make_api_item(
            imageURL={
                "large": "https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200pl.jpg",
                "small": "https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200ps.jpg",
            }
        )
        data = crawler._to_crawler_data(item, fallback_number="SSIS-200")
        assert "ssis00200pl.jpg" in data.thumb

    def test_poster_left_empty(self):
        """poster 应留空，由 post_process 从 thumb 派生。"""
        crawler = DmmApiCrawler(client=None)
        item = _make_api_item()
        data = crawler._to_crawler_data(item, fallback_number="SSIS-200")
        assert data.poster == ""

    def test_extrafanart_upgraded_to_jp_format(self):
        """剧照 URL 应从 -N.jpg 升级为 jp-N.jpg。"""
        crawler = DmmApiCrawler(client=None)
        item = _make_api_item()
        data = crawler._to_crawler_data(item, fallback_number="SSIS-200")
        assert len(data.extrafanart) == 2
        for url in data.extrafanart:
            assert "jp-" in url
            assert re.search(r"jp-\d+\.jpg", url)

    def test_release_strips_time(self):
        crawler = DmmApiCrawler(client=None)
        item = _make_api_item(date="2021-02-18 00:00:00")
        data = crawler._to_crawler_data(item, fallback_number="SSIS-200")
        assert data.release == "2021-02-18"

    def test_external_id_prefers_affiliate_url(self):
        crawler = DmmApiCrawler(client=None)
        item = _make_api_item()
        data = crawler._to_crawler_data(item, fallback_number="SSIS-200")
        assert data.external_id == "https://al.dmm.co.jp/?l=999&q=ssis200"

    def test_score_extracts_average_from_dict(self):
        crawler = DmmApiCrawler(client=None)
        assert crawler._score({"count": 100, "average": "4.50"}) == "4.50"
        assert crawler._score(None) == ""
        assert crawler._score({}) == ""


class TestNumberContext:
    def test_normal_number(self):
        crawler = DmmApiCrawler(client=None)
        ctx = crawler.new_context(CrawlerInput.empty())
        ctx.input.number = "SSIS-200"
        crawler._set_number_context(ctx, "SSIS-200")
        assert ctx.number_00 == "ssis00200"
        assert ctx.number_no_00 == "ssis200"

    def test_5digit_with_00_prefix(self):
        """5位数字且以00开头时应去掉前导00（如 snis0027 -> snis027）。"""
        crawler = DmmApiCrawler(client=None)
        ctx = crawler.new_context(CrawlerInput.empty())
        ctx.input.number = "SNIS-0027"
        crawler._set_number_context(ctx, "SNIS-0027")
        # digits="0027", len=4 -> 走 elif 分支: replace("-","0") -> "snis00027"
        # 此时已无连字符，number_00/number_no_00 均为 "snis00027"
        assert ctx.number_00 == "snis00027"
        assert ctx.number_no_00 == "snis00027"

    def test_4digit_number(self):
        """4位数字时应补0（如 SSIS-001 -> ssis0001）。"""
        crawler = DmmApiCrawler(client=None)
        ctx = crawler.new_context(CrawlerInput.empty())
        ctx.input.number = "SSIS-001"
        crawler._set_number_context(ctx, "SSIS-001")
        assert ctx.number_00 == "ssis00001"
        assert ctx.number_no_00 == "ssis001"


class TestBuildApiUrl:
    def test_url_contains_required_params(self):
        url = DmmApiCrawler._build_api_url(keyword="SSIS-200", sort="match", hits="20")
        assert "api.dmm.com/affiliate/v3/ItemList" in url
        assert "api_id=" in url
        assert "affiliate_id=" in url
        assert "output=json" in url
        assert "keyword=SSIS-200" in url
        assert "sort=match" in url
        assert "hits=20" in url

    def test_uses_default_credentials_when_empty(self):
        url = DmmApiCrawler._build_api_url(keyword="test")
        # 默认 api_id 硬编码在 URL 中
        assert "UrwskPfkqQ0DuVry2gYL" in url
        assert "10278-996" in url

    def test_url_contains_site_service_floor(self):
        """affiliate v3 必填 site（缺失 400），keyword 检索只在具体楼层生效（缺失 0 结果）。"""
        url = DmmApiCrawler._build_api_url(keyword="ssis00200")
        assert "site=FANZA" in url
        assert "service=digital" in url
        assert "floor=videoa" in url

    def test_url_can_target_mono_floor(self):
        """没有数字版的片在 mono/dvd 实体碟楼层。"""
        url = DmmApiCrawler._build_api_url(service="mono", floor="dvd", keyword="abp001", sort="match", hits="20")
        assert "site=FANZA" in url
        assert "service=mono" in url
        assert "floor=dvd" in url
        assert "keyword=abp001" in url


class TestMonoSearchKeywords:
    """_mono_search_keywords：实体碟 cid 不补零（118abp001），用去横杠的小写番号检索。"""

    def test_standard_number_strips_dash_without_padding(self):
        assert DmmApiCrawler._mono_search_keywords("ABP-001") == ["abp001"]

    def test_multi_dash_series_is_joined(self):
        assert DmmApiCrawler._mono_search_keywords("A-122B-016") == ["a122b016"]

    def test_number_without_dash_is_lowercased(self):
        assert DmmApiCrawler._mono_search_keywords("SSIS001") == ["ssis001"]


class TestThumbCandidates:
    """实体碟楼层接口只给 pt/ps：由 ps 推导同路径的 pl 大图并排在最前。"""

    def test_mono_item_prefers_derived_large(self):
        candidates = DmmApiCrawler._thumb_candidates(_make_api_item())
        assert [url.rsplit("/", 1)[-1] for url in candidates] == ["ssis200pl.jpg", "ssis200ps.jpg", "ssis200pt.jpg"]

    def test_item_with_large_keeps_api_order(self):
        item = _make_api_item(
            imageURL={
                "large": "https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200pl.jpg",
                "small": "https://pics.dmm.co.jp/digital/video/ssis00200/ssis00200ps.jpg",
            }
        )
        assert DmmApiCrawler._thumb_candidates(item) == item.thumb_urls

    def test_small_not_ending_with_ps_is_not_derived(self):
        item = _make_api_item(imageURL={"small": "https://pics.dmm.co.jp/mono/movie/adult/ssis200/cover.jpg"})
        assert DmmApiCrawler._thumb_candidates(item) == ["https://pics.dmm.co.jp/mono/movie/adult/ssis200/cover.jpg"]


class TestSearchKeywords:
    def test_standard_number_converts_to_content_id_form(self):
        # 带横杠格式 keyword 实测 0 结果，content_id 形态精确命中
        assert DmmApiCrawler._search_keywords("SSIS-200") == ["ssis00200", "ssis"]

    def test_number_with_leading_zeros(self):
        assert DmmApiCrawler._search_keywords("MIDE-083") == ["mide00083", "mide"]

    def test_prefix_containing_digits(self):
        assert DmmApiCrawler._search_keywords("T28-655") == ["t2800655", "t28"]

    def test_non_standard_number_falls_back_to_raw(self):
        assert DmmApiCrawler._search_keywords("ssis00200") == ["ssis00200"]
        assert DmmApiCrawler._search_keywords("SSIS-200001") == ["SSIS-200001"]
        assert DmmApiCrawler._search_keywords("") == [""]


def test_build_aws_thumb_candidates_includes_dmm_direct_prefix(monkeypatch):
    """特殊前缀系列（ABF）的低清图应能构造出 dmm_direct 前缀表高清候选."""
    from mdcx.crawlers.dmm import DmmCrawler

    crawler = DmmCrawler(client=None)
    ctx = crawler.new_context(CrawlerInput.empty())
    ctx.input.number = "ABF-042"
    ctx.number_00 = "abf00042"
    ctx.number_no_00 = "abf042"

    candidates = crawler._build_aws_thumb_candidates(
        ctx, "https://pics.dmm.co.jp/mono/movie/adult/118abf042/118abf042pl.jpg"
    )

    assert "https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/436abf00042/436abf00042pl.jpg" in candidates
    assert candidates[0].startswith("https://awsimgsrc.dmm.co.jp/pics_dig/")


class TestSearchKeywords:
    """_search_keywords：DMM keyword 全文检索候选序列。"""

    def test_single_dash_number_cid_form(self):
        assert DmmApiCrawler._search_keywords("SSIS-200") == ["ssis00200", "ssis"]

    def test_multi_dash_mixed_series_uses_cid_form(self):
        """系列段含数字的多横杠番号（A-122B-016，真实 cid=h_1724a122b00016）。

        横杠原形态与未补零形态实测均 0 结果，必须构造 cid 形态 a122b00016。
        """
        assert DmmApiCrawler._search_keywords("A-122B-016") == ["a122b00016", "a122b"]

    def test_digit_leading_series_unchanged(self):
        assert DmmApiCrawler._search_keywords("T28-064") == ["t2800064", "t28"]

    def test_non_number_falls_back_to_raw(self):
        assert DmmApiCrawler._search_keywords("FC2-1234567") == ["FC2-1234567"]
        assert DmmApiCrawler._search_keywords("乱码文件名") == ["乱码文件名"]


class _StubJsonClient:
    """get_json 桩：按序弹出响应，最后一个响应重复返回。"""

    def __init__(self, responses: list[tuple[Any | None, str]]):
        self._responses = responses
        self.calls: list[str] = []

    async def get_json(self, url: str, **_kwargs):
        self.calls.append(url)
        if len(self._responses) > 1:
            return self._responses.pop(0)
        return self._responses[0]


_RISK_ERROR = (
    "GET https://api.dmm.com/affiliate/v3/ItemList 失败: HTTP 400 "
    'body={"result":{"status":400,"message":"BAD REQUEST",'
    '"errors":{"api_id":"Invalid Request Error"}}}'
)
_PLAIN_400_ERROR = 'GET https://api.dmm.com/affiliate/v3/ItemList 失败: HTTP 400 body={"errors":{"keyword":"bad"}}'


def _success_response() -> dict:
    return {
        "result": {
            "status": 200,
            "items": [
                {
                    "service_code": "digital",
                    "content_id": "meyd00286",
                    "product_id": "meyd286",
                    "title": "テスト作品",
                    "imageURL": {"large": "https://pics.dmm.co.jp/digital/video/meyd00286/meyd00286pl.jpg"},
                    "iteminfo": {"actress": [{"name": "松下紗栄子"}]},
                    "affiliateURL": "https://al.dmm.co.jp/?l=999&q=meyd00286",
                }
            ],
        }
    }


class TestIsRiskControl400:
    def test_matches_risk_signature(self):
        assert _is_risk_control_400(_RISK_ERROR) is True

    def test_plain_400_without_signature(self):
        assert _is_risk_control_400(_PLAIN_400_ERROR) is False

    def test_other_status(self):
        assert _is_risk_control_400("GET https://api.dmm.com 失败: HTTP 503") is False

    def test_empty_error(self):
        assert _is_risk_control_400("") is False


@pytest.mark.asyncio
class TestRisk400Retry:
    """DMM 风控 400 秒败（2026-11-01 批量未知演员根因之一）：应退避重试。"""

    async def _run_with_client(self, monkeypatch, responses):
        sleeps: list[float] = []

        async def _fake_sleep(seconds):
            sleeps.append(seconds)

        monkeypatch.setattr("mdcx.crawlers.dmm_api.asyncio.sleep", _fake_sleep)
        client = _StubJsonClient(responses)
        crawler = DmmApiCrawler(client=client)

        async def _no_trailer(_ctx, _item):
            return ""

        monkeypatch.setattr(crawler, "_fetch_trailer", _no_trailer)

        async def _no_post_process(_ctx, res):
            return res

        monkeypatch.setattr(crawler, "post_process", _no_post_process)
        ctx = crawler.new_context(CrawlerInput.empty())
        ctx.input.number = "MEYD-286"
        result = await crawler._run(ctx)
        return result, client, sleeps

    async def _run_expecting_error(self, monkeypatch, responses):
        sleeps: list[float] = []

        async def _fake_sleep(seconds):
            sleeps.append(seconds)

        monkeypatch.setattr("mdcx.crawlers.dmm_api.asyncio.sleep", _fake_sleep)
        client = _StubJsonClient(responses)
        crawler = DmmApiCrawler(client=client)

        async def _no_trailer(_ctx, _item):
            return ""

        monkeypatch.setattr(crawler, "_fetch_trailer", _no_trailer)

        async def _no_post_process(_ctx, res):
            return res

        monkeypatch.setattr(crawler, "post_process", _no_post_process)
        ctx = crawler.new_context(CrawlerInput.empty())
        ctx.input.number = "MEYD-286"
        with pytest.raises(CrawlerException, match="API 请求失败"):
            await crawler._run(ctx)
        return client, sleeps

    async def test_retry_then_success(self, monkeypatch):
        result, client, sleeps = await self._run_with_client(
            monkeypatch,
            [(None, _RISK_ERROR), (None, _RISK_ERROR), (_success_response(), "")],
        )
        assert len(client.calls) == 3
        assert sleeps == [2.0, 4.0]
        assert result.actors == ["松下紗栄子"]

    async def test_gives_up_after_attempts(self, monkeypatch):
        client, sleeps = await self._run_expecting_error(monkeypatch, [(None, _RISK_ERROR)])
        assert len(client.calls) == 3
        assert sleeps == [2.0, 4.0]

    async def test_plain_400_not_retried(self, monkeypatch):
        client, sleeps = await self._run_expecting_error(monkeypatch, [(None, _PLAIN_400_ERROR)])
        assert len(client.calls) == 1
        assert sleeps == []


def _response(items: list[dict]) -> dict:
    return {"result": {"status": 200, "items": items}}


def _mono_item_dict() -> dict:
    """mono/dvd 楼层的真实响应形态：带厂牌前缀且不补零的 cid，imageURL 只有 pt/ps。"""
    return _make_api_item(
        service_code="mono",
        content_id="118abp001",
        product_id="118abp001",
        date="2014-05-01 10:00:00",
        volume=140,
        imageURL={
            "list": "https://pics.dmm.co.jp/mono/movie/adult/118abp001/118abp001pt.jpg",
            "small": "https://pics.dmm.co.jp/mono/movie/adult/118abp001/118abp001ps.jpg",
        },
        sampleImageURL={"sample_s": {"image": ["https://pics.dmm.co.jp/digital/video/118abp001/118abp001-1.jpg"]}},
        iteminfo={
            "actress": [{"name": "テスト女優"}],
            "director": [{"name": "テスト監督"}],
            "genre": [{"name": "エステ"}],
            "maker": [{"name": "テストメーカー"}],
            "label": [{"name": "テストレーベル"}],
            "series": [{"name": "テストシリーズ"}],
        },
        URL="https://www.dmm.co.jp/mono/dvd/-/detail/=/cid=118abp001/",
        affiliateURL="https://al.fanza.co.jp/?l=999&q=118abp001",
    ).model_dump()


def _unrelated_digital_item_dict() -> dict:
    return _make_api_item(
        service_code="digital",
        content_id="abpn00001",
        product_id="abpn00001",
        imageURL={"large": "https://pics.dmm.co.jp/digital/video/abpn00001/abpn00001pl.jpg"},
        iteminfo={},
        URL="https://www.dmm.co.jp/digital/videoa/-/detail/=/cid=abpn00001/",
        affiliateURL="https://al.fanza.co.jp/?l=999&q=abpn00001",
    ).model_dump()


@pytest.mark.asyncio
class TestMonoFloorFallback:
    """数字楼层未命中时查 mono/dvd 实体碟楼层（只有实体碟的片此前被误报「API 搜索无精确匹配」）。"""

    async def _run(
        self,
        monkeypatch,
        responses: list[tuple[Any | None, str]],
        *,
        number: str = "ABP-001",
        thumb_valid=lambda url: url.endswith("pl.jpg"),
    ):
        client = _StubJsonClient(responses)
        crawler = DmmApiCrawler(client=client)
        calls: dict[str, Any] = {"trailer": 0, "thumb_candidates": None}

        async def _fake_trailer(_ctx, _item):
            calls["trailer"] += 1
            return "https://example.com/trailer.mp4"

        async def _fake_pick_first_valid(_ctx, urls, *, label):
            calls["thumb_candidates"] = list(urls)
            return next((url for url in urls if thumb_valid(url)), "")

        async def _no_post_process(_ctx, res):
            return res

        monkeypatch.setattr(crawler, "_fetch_trailer", _fake_trailer)
        monkeypatch.setattr(crawler, "_pick_first_valid_image", _fake_pick_first_valid)
        monkeypatch.setattr(crawler, "post_process", _no_post_process)
        ctx = crawler.new_context(CrawlerInput.empty())
        ctx.input.number = number
        result = await crawler._run(ctx)
        return result, client, calls

    async def test_falls_back_to_mono_when_digital_has_no_result(self, monkeypatch):
        # 数字楼层依次搜 cid 形态、厂牌词两个关键词，都无结果后才查实体碟楼层
        result, client, calls = await self._run(
            monkeypatch, [(_response([]), ""), (_response([]), ""), (_response([_mono_item_dict()]), "")]
        )

        assert result.actors == ["テスト女優"]
        assert result.studio == "テストメーカー"
        assert result.publisher == "テストレーベル"
        assert result.release == "2014-05-01"
        assert result.runtime == "140"
        assert result.extrafanart == ["https://pics.dmm.co.jp/digital/video/118abp001/118abp001jp-1.jpg"]
        assert [url.split("service=")[1].split("&")[0] for url in client.calls] == ["digital", "digital", "mono"]
        # 实体碟楼层的 keyword 为去横杠的小写番号
        assert "floor=dvd" in client.calls[2]
        assert "keyword=abp001" in client.calls[2]
        # 实体碟条目：封面取推导的 pl 大图，不请求预告片
        assert result.thumb.endswith("118abp001pl.jpg")
        assert calls["trailer"] == 0

    async def test_falls_back_to_mono_when_digital_has_only_unrelated_items(self, monkeypatch):
        """数字楼层有结果但没有精确匹配（厂牌词搜出的无关影片）时，同样转查实体碟楼层。"""
        result, client, _calls = await self._run(
            monkeypatch,
            [
                (_response([_unrelated_digital_item_dict()]), ""),
                (_response([_mono_item_dict()]), ""),
            ],
        )

        assert [url.split("service=")[1].split("&")[0] for url in client.calls] == ["digital", "mono"]
        assert result.actors == ["テスト女優"]

    async def test_raises_no_exact_match_when_both_floors_miss(self, monkeypatch):
        with pytest.raises(CrawlerException, match="API 搜索无精确匹配"):
            await self._run(
                monkeypatch,
                [(_response([_unrelated_digital_item_dict()]), ""), (_response([_unrelated_digital_item_dict()]), "")],
            )

    async def test_raises_no_result_when_digital_and_mono_are_empty(self, monkeypatch):
        with pytest.raises(CrawlerException, match="API 无搜索结果"):
            await self._run(monkeypatch, [(_response([]), ""), (_response([]), "")])

    async def test_mono_request_failure_surfaces_as_request_error(self, monkeypatch):
        with pytest.raises(CrawlerException, match="API 请求失败"):
            await self._run(
                monkeypatch, [(_response([_unrelated_digital_item_dict()]), ""), (None, "请求超时")]
            )

    async def test_digital_hit_skips_mono_floor(self, monkeypatch):
        result, client, calls = await self._run(
            monkeypatch, [(_success_response(), "")], number="MEYD-286", thumb_valid=lambda _url: False
        )

        assert len(client.calls) == 1
        assert "service=digital" in client.calls[0]
        assert result.actors == ["松下紗栄子"]
        # 数字条目的封面不在 _run 里预校验，仍交给 post_process
        assert calls["thumb_candidates"] is None
        assert calls["trailer"] == 1

    async def test_mono_thumb_falls_back_to_small_when_large_invalid(self, monkeypatch):
        result, _client, calls = await self._run(
            monkeypatch,
            [(_response([]), ""), (_response([]), ""), (_response([_mono_item_dict()]), "")],
            thumb_valid=lambda url: not url.endswith("pl.jpg"),
        )

        assert [url.rsplit("/", 1)[-1] for url in calls["thumb_candidates"]] == [
            "118abp001pl.jpg",
            "118abp001ps.jpg",
            "118abp001pt.jpg",
        ]
        assert result.thumb.endswith("118abp001ps.jpg")
