import hashlib
import json
import secrets
from datetime import date, time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings

from astrospect.chatbot import (
    SOURCES,
    ask_chart_guide,
    build_chart_context,
    summarize_placement,
)
from astrospect.forms import BirthChartForm
from astrospect.models import SavedChart
from astrospect.services import (
    BirthplaceLookupError,
    calculate_birth_chart,
    calculate_daily_sign_changes,
    generate_chart_svg,
    resolve_birthplace,
    style_chart_svg,
)
from astrospect.views import (
    PLACEMENT_SUMMARY_VERSION,
    chat,
    placement_summary,
)


class AIProviderTests(SimpleTestCase):
    def test_chat_and_summaries_stay_disabled_without_an_explicit_model(self):
        request_factory = RequestFactory()

        with override_settings(AI_API_KEY="test-api-key", AI_MODEL=""):
            chat_response = chat(request_factory.post("/chat/"))
            summary_request = request_factory.post(
                "/placement-summary/",
                {"placement": "sun"},
            )
            summary_request.session = {
                "placement_summary_version": PLACEMENT_SUMMARY_VERSION,
                "placement_summaries": {},
            }
            with patch(
                "astrospect.views.active_chart",
                return_value=(None, {
                    "planets": [{"name": "Sun", "sign": "Leo"}],
                    "angles": [],
                }),
            ):
                summary_response = placement_summary(summary_request)

        self.assertEqual(chat_response.status_code, 503)
        self.assertEqual(summary_response.status_code, 503)
        self.assertIn(
            "isn't available right now",
            json.loads(chat_response.content)["error"],
        )
        self.assertIn(
            "isn't available right now",
            json.loads(summary_response.content)["error"],
        )

    @override_settings(AI_API_KEY="", AI_MODEL="")
    def test_cached_summary_remains_available_without_ai_configuration(self):
        request = RequestFactory().post(
            "/placement-summary/",
            {"placement": "sun"},
        )
        cached_result = {"summary": "Previously generated.", "sources": []}
        request.session = {
            "placement_summary_version": PLACEMENT_SUMMARY_VERSION,
            "placement_summaries": {"sun": cached_result},
        }

        with patch(
            "astrospect.views.active_chart",
            return_value=(None, {
                "planets": [{"name": "Sun", "sign": "Leo"}],
                "angles": [],
            }),
        ), patch("astrospect.views.summarize_placement") as summarize:
            response = placement_summary(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content), cached_result)
        summarize.assert_not_called()

    @override_settings(
        AI_API_KEY="test-hf-token",
        AI_BASE_URL="https://router.huggingface.co/v1",
        AI_MODEL="test-model",
        AI_TIMEOUT_SECONDS=60,
    )
    def test_chat_uses_hugging_face_settings_without_provider_specific_json_mode(self):
        client = MagicMock()
        client.chat.completions.create.return_value.choices = [
            MagicMock(message=MagicMock(content=(
                '{"answer":"a **chart-based** answer. it may help. [source: BPHS] [source: ] '
                '[BPHS] [1] (BPHS) [Brihat Parashara Hora Shastra]",'
                '"reflection":"what resonates **here**?",'
                '"source_ids":["BPHS"]}'
            )))
        ]

        with patch("astrospect.chatbot.OpenAI", return_value=client) as openai_client:
            result = ask_chart_guide({}, "What stands out?", [])

        openai_client.assert_called_once_with(
            api_key="test-hf-token",
            base_url="https://router.huggingface.co/v1",
            timeout=60,
            max_retries=0,
        )
        request = client.chat.completions.create.call_args.kwargs
        self.assertEqual(request["model"], "test-model")
        self.assertNotIn("response_format", request)
        self.assertEqual(result["answer"], "A chart-based answer. It may help.")
        self.assertEqual(result["reflection"], "What resonates here?")


class PlacementSummaryViewTests(TestCase):
    def setUp(self):
        session = self.client.session
        session["chart_context"] = {
            "zodiac": "tropical",
            "house_system": "whole_sign",
            "birth_time_known": True,
            "planets": [
                {
                    "name": "Sun",
                    "sign": "Virgo",
                    "degree": 4.2,
                    "house": 1,
                    "house_sign": "Virgo",
                    "house_topic": "self, body, and approach",
                    "essential_dignity": [],
                }
            ],
            "angles": [],
        }
        session["chart_svg"] = "<svg>chart</svg>"
        session.save()

    def test_returns_ai_summary_for_chart_placement(self):
        result = {
            "summary": "A plain-language traditional interpretation.",
            "sources": [
                {
                    "id": "BPHS",
                    "title": "Brihat Parashara Hora Shastra",
                    "url": "https://example.test/source",
                }
            ],
        }
        with patch("astrospect.views.summarize_placement", return_value=result):
            response = self.client.post(
                "/placement-summary/",
                {"placement": "sun"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), result)

    def test_reopening_placement_reuses_cached_summary(self):
        result = {
            "summary": "Moon in Gemini connects thought with home and roots.",
            "sources": [],
        }
        with patch("astrospect.views.summarize_placement", return_value=result) as generate:
            first = self.client.post("/placement-summary/", {"placement": "sun"})
            second = self.client.post("/placement-summary/", {"placement": "sun"})

        self.assertEqual(first.json(), result)
        self.assertEqual(second.json(), result)
        generate.assert_called_once()

    def test_saved_chart_link_loads_chart_without_prior_browser_session(self):
        save_response = self.client.post(
            "/chart/save/",
            {"chart_name": "Test Chart"},
        )
        token = urlsplit(save_response.json()["url"]).path.strip("/").split("/")[-1]
        chart = SavedChart.objects.get(
            token_digest=hashlib.sha256(token.encode("ascii")).hexdigest(),
        )
        another_browser = Client()

        response = another_browser.get(urlsplit(save_response.json()["url"]).path)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Sun in Virgo")
        self.assertContains(response, "Test Chart")
        self.assertContains(response, save_response.json()["url"])
        self.assertContains(response, "Copy link")
        self.assertContains(response, "Anyone with this private link can view this saved chart.")
        self.assertNotContains(response, "No special sign condition")
        self.assertEqual(another_browser.session["saved_chart_id"], chart.pk)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertEqual(
            response["X-Robots-Tag"],
            "noindex, nofollow, noarchive",
        )

    def test_saving_chart_stores_only_token_digest_and_available_summaries(self):
        token = secrets.token_urlsafe(32)
        summary = {"summary": "A saved placement summary.", "sources": []}
        session = self.client.session
        session["placement_summaries"] = {"sun": summary}
        session["placement_summary_version"] = PLACEMENT_SUMMARY_VERSION
        session.save()

        with patch("astrospect.views.secrets.token_urlsafe", return_value=token) as generate_token:
            response = self.client.post(
                "/chart/save/",
                {"chart_name": "Test Chart"},
            )

        self.assertEqual(response.status_code, 200)
        generate_token.assert_called_once_with(32)
        saved = SavedChart.objects.get()
        self.assertEqual(
            saved.token_digest,
            hashlib.sha256(token.encode("ascii")).hexdigest(),
        )
        self.assertNotIn(token, saved.token_digest)
        self.assertEqual(saved.chart_svg, "<svg>chart</svg>")
        self.assertEqual(saved.placement_summaries, {"sun": summary})
        self.assertEqual(response.json()["url"], f"http://testserver/saved/{token}/")
        self.assertEqual(response["Cache-Control"], "private, no-store")

    def test_saved_chart_summary_is_cached_in_database(self):
        token = secrets.token_urlsafe(32)
        chart = SavedChart.objects.create(
            token_digest=hashlib.sha256(token.encode("ascii")).hexdigest(),
            chart_context=self.client.session["chart_context"],
            chart_svg="<svg>chart</svg>",
            has_birth_time=True,
        )
        session = self.client.session
        session["saved_chart_id"] = chart.pk
        session.save()
        result = {"summary": "Stable saved summary.", "sources": []}

        with patch("astrospect.views.summarize_placement", return_value=result) as generate:
            first = self.client.post("/placement-summary/", {"placement": "sun"})
            second = self.client.post("/placement-summary/", {"placement": "sun"})

        self.assertEqual(first.json(), result)
        self.assertEqual(second.json(), result)
        generate.assert_called_once()
        chart.refresh_from_db()
        self.assertEqual(chart.placement_summaries["sun"], result)

    def test_private_link_can_delete_its_saved_chart(self):
        save_response = self.client.post("/chart/save/", {"chart_name": "Test Chart"})
        token = urlsplit(save_response.json()["url"]).path.strip("/").split("/")[-1]
        chart = SavedChart.objects.get(
            token_digest=hashlib.sha256(token.encode("ascii")).hexdigest(),
        )

        response = self.client.post(f"/saved/{token}/delete/")

        self.assertEqual(response.status_code, 302)
        self.assertFalse(SavedChart.objects.filter(pk=chart.pk).exists())

    def test_rejects_placement_not_in_session_chart(self):
        with patch("astrospect.views.summarize_placement") as summarize:
            response = self.client.post(
                "/placement-summary/",
                {"placement": "pluto"},
            )

        self.assertEqual(response.status_code, 400)
        summarize.assert_not_called()

    def test_requires_post(self):
        response = self.client.get("/placement-summary/")

        self.assertEqual(response.status_code, 405)


class TraditionalChartContextTests(TestCase):
    def test_birth_time_without_location_is_used_as_utc_planetary_time(self):
        with patch("astrospect.services.AstrologicalSubject") as subject_factory:
            calculate_birth_chart(
                {
                    "name": "Test",
                    "birth_date": date(1997, 9, 22),
                    "birth_time": time(13, 5),
                    "has_birth_location": False,
                },
                "UTC",
            )

        kwargs = subject_factory.call_args.kwargs
        self.assertEqual((kwargs["hour"], kwargs["minute"]), (13, 5))
        self.assertEqual(kwargs["tz_str"], "UTC")
        self.assertEqual((kwargs["lat"], kwargs["lng"]), (0, 0))

    def test_selected_zodiac_and_house_system_are_sent_to_kerykeion(self):
        with patch("astrospect.services.AstrologicalSubject") as subject_factory:
            calculate_birth_chart(
                {
                    "birth_date": date(1961, 7, 1),
                    "birth_time": time(19, 45),
                    "latitude": 52.8278528,
                    "longitude": 0.5059864,
                    "zodiac_system": "sidereal",
                    "house_system": "placidus",
                },
                "Europe/London",
            )

        kwargs = subject_factory.call_args.kwargs
        self.assertEqual(kwargs["zodiac_type"], "Sidereal")
        self.assertEqual(kwargs["sidereal_mode"], "LAHIRI")
        self.assertEqual(kwargs["houses_system_identifier"], "P")

    def test_placidus_context_uses_calculated_house_cusps_and_assignments(self):
        house_names = (
            "first_house", "second_house", "third_house", "fourth_house",
            "fifth_house", "sixth_house", "seventh_house", "eighth_house",
            "ninth_house", "tenth_house", "eleventh_house", "twelfth_house",
        )
        chart_points = {
            "ascendant": SimpleNamespace(
                sign_num=0, position=12.5, house="First_House",
            ),
            "descendant": SimpleNamespace(
                sign_num=6, position=12.5, house="Seventh_House",
            ),
            "medium_coeli": SimpleNamespace(
                sign_num=9, position=12.5, house="Tenth_House",
            ),
            "imum_coeli": SimpleNamespace(
                sign_num=3, position=12.5, house="Fourth_House",
            ),
        }
        chart_points.update({
            name: SimpleNamespace(
                sign_num=0, position=12.5, retrograde=False,
                house="Tenth_House",
            )
            for name in (
                "sun", "moon", "mercury", "venus",
                "mars", "jupiter", "saturn",
            )
        })
        chart_points.update({
            house_name: SimpleNamespace(
                sign_num=8 if house_name == "tenth_house" else index,
            )
            for index, house_name in enumerate(house_names)
        })

        context = build_chart_context(
            SimpleNamespace(**chart_points),
            has_birth_time=True,
            has_birth_location=True,
            zodiac_system="sidereal",
            house_system="placidus",
            ayanamsa="lahiri",
        )
        sun = next(planet for planet in context["planets"] if planet["name"] == "Sun")

        self.assertEqual(context["zodiac"], "sidereal")
        self.assertEqual(context["ayanamsa"], "lahiri")
        self.assertEqual(context["houses"][9]["sign"], "Sagittarius")
        self.assertEqual(sun["house"], 10)
        self.assertEqual(sun["house_sign"], "Sagittarius")

    def test_ascendant_sets_the_whole_sign_house_sequence(self):
        chart = SimpleNamespace(
            ascendant=SimpleNamespace(sign_num=8, position=12.5),
            descendant=SimpleNamespace(sign_num=2, position=12.5),
            medium_coeli=SimpleNamespace(sign_num=5, position=12.5),
            imum_coeli=SimpleNamespace(sign_num=11, position=12.5),
            sun=SimpleNamespace(sign_num=8, position=12.5, retrograde=False),
            moon=SimpleNamespace(sign_num=1, position=12.5, retrograde=False),
            mercury=SimpleNamespace(sign_num=5, position=12.5, retrograde=False),
            venus=SimpleNamespace(sign_num=7, position=12.5, retrograde=False),
            mars=SimpleNamespace(sign_num=9, position=12.5, retrograde=False),
            jupiter=SimpleNamespace(sign_num=3, position=12.5, retrograde=False),
            saturn=SimpleNamespace(sign_num=0, position=12.5, retrograde=False),
        )

        context = build_chart_context(chart, True)

        self.assertEqual(context["ascendant"]["sign"], "Sagittarius")
        self.assertEqual(context["whole_sign_houses"][0]["sign"], "Sagittarius")
        self.assertEqual(context["whole_sign_houses"][1]["sign"], "Capricorn")
        self.assertEqual(context["whole_sign_houses"][-1]["sign"], "Scorpio")

    def test_unknown_birthplace_suppresses_houses_and_records_sign_changes(self):
        chart = SimpleNamespace(
            ascendant=SimpleNamespace(sign_num=8, position=12.5),
            sun=SimpleNamespace(sign_num=5, position=12.5, retrograde=False),
            moon=SimpleNamespace(sign_num=2, position=12.5, retrograde=False),
            mercury=SimpleNamespace(sign_num=5, position=12.5, retrograde=False),
            venus=SimpleNamespace(sign_num=7, position=12.5, retrograde=False),
            mars=SimpleNamespace(sign_num=9, position=12.5, retrograde=False),
            jupiter=SimpleNamespace(sign_num=3, position=12.5, retrograde=False),
            saturn=SimpleNamespace(sign_num=0, position=12.5, retrograde=False),
        )
        context = build_chart_context(
            chart,
            has_birth_time=False,
            has_birth_location=False,
            daily_sign_changes={"Moon": ["Gemini", "Cancer"]},
        )
        moon = next(planet for planet in context["planets"] if planet["name"] == "Moon")

        self.assertEqual(context["angles"], [])
        self.assertEqual(context["whole_sign_houses"], [])
        self.assertIsNone(moon["house"])
        self.assertEqual(moon["possible_sign_change"], ["Gemini", "Cancer"])

    def test_entered_time_without_birthplace_is_recorded_but_has_no_houses(self):
        chart = SimpleNamespace(**{
            name.lower(): SimpleNamespace(sign_num=5, position=12.5, retrograde=False)
            for name in ("Sun", "Moon", "Mercury", "Venus", "Mars", "Jupiter", "Saturn")
        })
        context = build_chart_context(
            chart,
            has_birth_time=True,
            has_birth_location=False,
        )
        self.assertTrue(context["birth_time_known"])
        self.assertEqual(context["birth_time_basis"], "UTC approximation without birthplace")
        self.assertFalse(context["house_data_available"])
        self.assertEqual(context["angles"], [])
        self.assertTrue(all(planet["house"] is None for planet in context["planets"]))

    def test_daily_sign_change_detector_checks_all_traditional_planets(self):
        with patch("astrospect.services.AstrologicalSubject") as subject_factory:
            subject_factory.side_effect = [
                SimpleNamespace(**{
                    name.lower(): SimpleNamespace(sign_num=0)
                    for name in ("Sun", "Moon", "Mercury", "Venus", "Mars", "Jupiter", "Saturn")
                }),
                SimpleNamespace(**{
                    name.lower(): SimpleNamespace(
                        sign_num=1 if name == "Moon" else 0
                    )
                    for name in ("Sun", "Moon", "Mercury", "Venus", "Mars", "Jupiter", "Saturn")
                }),
            ]
            changes = calculate_daily_sign_changes({
                "birth_date": date(1997, 9, 22),
            })

        self.assertEqual(changes, {"Moon": ["Aries", "Taurus"]})

    def test_calculates_sign_dignity_separately_from_house_strength(self):
        chart = SimpleNamespace(
            ascendant=SimpleNamespace(sign_num=0, position=12.5),
            descendant=SimpleNamespace(sign_num=6, position=12.5),
            medium_coeli=SimpleNamespace(sign_num=9, position=12.5),
            imum_coeli=SimpleNamespace(sign_num=3, position=12.5),
            sun=SimpleNamespace(sign_num=0, position=12.5, retrograde=False),
            moon=SimpleNamespace(sign_num=1, position=12.5, retrograde=False),
            mercury=SimpleNamespace(sign_num=5, position=12.5, retrograde=False),
            venus=SimpleNamespace(sign_num=7, position=12.5, retrograde=False),
            mars=SimpleNamespace(sign_num=9, position=12.5, retrograde=False),
            jupiter=SimpleNamespace(sign_num=3, position=12.5, retrograde=False),
            saturn=SimpleNamespace(sign_num=0, position=12.5, retrograde=False),
        )

        context = build_chart_context(chart, True)
        planets = {planet["name"]: planet for planet in context["planets"]}

        self.assertEqual(planets["Sun"]["essential_dignity"], ["exalted"])
        self.assertEqual(planets["Sun"]["house"], 1)
        self.assertEqual(planets["Sun"]["house_strength"], "angular")
        self.assertEqual(
            planets["Mercury"]["essential_dignity"],
            ["own sign", "exalted"],
        )
        self.assertEqual(planets["Saturn"]["essential_dignity"], ["debilitated"])

    def test_only_approved_jyotisha_source_is_available_to_summaries(self):
        self.assertEqual([source["id"] for source in SOURCES], ["BPHS"])

    def test_planet_summary_receives_planet_sign_house_topic_and_condition(self):
        client = MagicMock()
        client.chat.completions.create.return_value.choices = [
            MagicMock(message=MagicMock(
                content='Moon in Gemini brings "quick" reflection into close partnerships.'
            ))
        ]
        placement = {
            "name": "Moon",
            "sign": "Gemini",
            "house": 7,
            "house_sign": "Gemini",
            "house_topic": "partnerships and agreements",
            "essential_dignity": [],
            "house_strength": "non-angular",
        }

        with patch("astrospect.chatbot.OpenAI", return_value=client):
            result = summarize_placement(
                {
                    "zodiac": "sidereal",
                    "house_system": "placidus",
                    "ayanamsa": "lahiri",
                },
                placement,
            )

        supplied_facts = client.chat.completions.create.call_args.kwargs["messages"][1]["content"]
        self.assertIn('"Moon"', supplied_facts)
        self.assertIn('"Gemini"', supplied_facts)
        self.assertIn('"house": 7', supplied_facts)
        self.assertIn('"zodiac": "sidereal"', supplied_facts)
        self.assertIn('"house_system": "placidus"', supplied_facts)
        self.assertIn('"ayanamsa": "lahiri"', supplied_facts)
        self.assertIn("partnerships and agreements", supplied_facts)
        self.assertIn('"essential_dignity": []', supplied_facts)
        self.assertEqual(
            result["summary"],
            'Moon in Gemini brings "quick" reflection into close partnerships.',
        )
        self.assertNotIn("sources", result)
        kwargs = client.chat.completions.create.call_args.kwargs
        self.assertNotIn("response_format", kwargs)
        self.assertIn(
            "ONLY placement being explained is Moon in Gemini",
            kwargs["messages"][0]["content"],
        )
        self.assertIn("NOT the Ascendant", kwargs["messages"][0]["content"])
        self.assertNotIn('"ascendant"', supplied_facts)

    def test_ascendant_summary_receives_lagna_and_method_house_facts(self):
        client = MagicMock()
        client.chat.completions.create.return_value.choices = [
            MagicMock(message=MagicMock(
                content="Sagittarius rising can suggest an open and exploratory approach."
            ))
        ]
        context = {
            "zodiac": "tropical",
            "house_system": "whole_sign",
            "ascendant": {"sign": "Sagittarius"},
            "houses": [
                {"house": 1, "sign": "Sagittarius"},
                {"house": 2, "sign": "Capricorn"},
            ],
        }

        with patch("astrospect.chatbot.OpenAI", return_value=client):
            result = summarize_placement(context, {
                "name": "Ascendant",
                "sign": "Sagittarius",
            })

        messages = client.chat.completions.create.call_args.kwargs["messages"]
        self.assertIn("first impression", messages[0]["content"])
        self.assertIn("supplied house system", messages[0]["content"])
        self.assertIn('"Sagittarius"', messages[1]["content"])
        self.assertIn('"houses": [{"house": 1', messages[1]["content"])
        self.assertIn("Sagittarius", result["summary"])
        self.assertIn("Ascendant", result["summary"])

    def test_non_ascendant_summary_falls_back_when_model_explains_ascendant(self):
        client = MagicMock()
        client.chat.completions.create.return_value.choices = [
            MagicMock(message=MagicMock(
                content="Your Ascendant shapes how you approach relationships."
            ))
        ]
        with patch("astrospect.chatbot.OpenAI", return_value=client):
            result = summarize_placement(
                {"zodiac": "tropical", "house_system": "whole_sign"},
                {
                    "name": "Venus",
                    "sign": "Taurus",
                    "house": 7,
                    "house_topic": "partnerships and agreements",
                },
            )
        self.assertIn("Venus in Taurus", result["summary"])
        self.assertIn("whole-sign house 7", result["summary"])
        self.assertNotIn("Ascendant", result["summary"])

    def test_house_labels_follow_the_wheel_and_colors_follow_elements(self):
        svg = (
            "<svg viewBox='40 40 500 500'><title>Chart</title>"
            "<!-- Colors --><style>:root { "
            "--kerykeion-chart-color-zodiac-bg-0: #ff7200; "
            "--kerykeion-chart-color-zodiac-icon-0: #ff7200; "
            "--kerykeion-chart-color-houses-radix-line: #ff0000; "
            "--kerykeion-chart-color-zodiac-radix-ring-0: #ff0000; "
            "--kerykeion-chart-color-zodiac-transit-ring-0: #ff0000; "
            "}</style><g kr:node='HouseNumber'><text "
            "style='fill: #000000; font-size: 14px'><tspan "
            "x='51.54' y='292.69'>1</tspan></text></g>"
            "<g kr:node='ChartPoint' kr:house='Fifth_House' "
            "kr:sign='Ari' kr:slug='Saturn'></g></svg>"
        )
        with patch("astrospect.services.KerykeionChartSVG") as chart_svg:
            chart_svg.return_value.makeWheelOnlyTemplate.return_value = svg
            result = generate_chart_svg(object(), show_houses=True)

        self.assertIn("viewBox='-10 -10 600 570'", result)
        self.assertIn("x='51.54' y='292.69'>1</tspan>", result)
        self.assertNotIn("1st House", result)
        self.assertNotIn("Whole-sign house labels", result)
        self.assertNotIn("textPath", result)
        self.assertIn("--kerykeion-chart-color-zodiac-bg-0: #e0a050", result)
        self.assertIn("--kerykeion-chart-color-zodiac-icon-0: #f5c879", result)
        self.assertIn("--kerykeion-chart-color-houses-radix-line: #efe5d3", result)
        self.assertIn("--kerykeion-chart-color-zodiac-radix-ring-0: #efe5d3", result)
        self.assertIn("--kerykeion-chart-color-zodiac-transit-ring-0: #efe5d3", result)
        self.assertIn("--kerykeion-chart-color-saturn: #f5c879", result)

    def test_chart_saved_with_the_old_colors_is_shown_with_the_night_colors(self):
        old_svg = (
            "<svg viewBox='40 40 500 500' "
            "style='background-color: var(--kerykeion-chart-color-paper-1)'>"
            "<style>:root { --kerykeion-chart-color-paper-1: #ffffff; "
            "--kerykeion-chart-color-house-number: #292824; }</style>"
            "<g kr:node='Main_Content' transform='translate(50,50)'>"
            "<g kr:node='HouseNumber'><text style='fill: #292824; font-size: 14px; "
            "font-family: sans-serif'><tspan x='51.54' y='292.69'>1</tspan></text></g>"
            "<g kr:node='ChartPoint' kr:house='Fifth_House' kr:sign='Ari' "
            "kr:slug='Saturn' style='--kerykeion-chart-color-saturn: #a35428'></g>"
            "</g></svg>"
        )
        result = style_chart_svg(old_svg)

        self.assertIn("viewBox='-10 -10 600 570'", result)
        self.assertIn("background-color: transparent", result)
        self.assertIn("--kerykeion-chart-color-paper-1: #151a40", result)
        self.assertIn("x='51.54' y='292.69'>1</tspan>", result)
        self.assertNotIn("#292824", result)
        self.assertNotIn("#a35428", result)
        self.assertEqual(result.count(" style='--kerykeion-chart-color-sun"), 1)
        self.assertEqual(result.count("class='wheel-ground'"), 1)
        self.assertEqual(style_chart_svg(result), result)


class ChartPagePlacementTests(TestCase):
    def test_birthplace_is_optional_but_partial_selection_is_explained(self):
        form = BirthChartForm(data={
            "birth_month": "9",
            "birth_day": "22",
            "birth_year": "1997",
            "birthplace": "",
            "location_id": "",
            "latitude": "",
            "longitude": "",
            "birth_timezone": "",
            "birth_time": "",
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertFalse(form.cleaned_data["has_birth_location"])

        partial_form = BirthChartForm(data={
            "birth_month": "9",
            "birth_day": "22",
            "birth_year": "1997",
            "birthplace": "New York",
            "location_id": "some-location-id",
            "latitude": "",
            "longitude": "",
            "birth_timezone": "",
            "birth_time": "",
        })
        self.assertFalse(partial_form.is_valid())
        self.assertIn(
            "Choose a suggestion",
            str(partial_form.non_field_errors()),
        )

    def test_birthplace_text_without_suggestion_is_valid_for_server_lookup(self):
        form = BirthChartForm(data={
            "birth_month": "9",
            "birth_day": "22",
            "birth_year": "1997",
            "birthplace": "Miami, Florida",
            "location_id": "",
            "latitude": "",
            "longitude": "",
            "birth_timezone": "",
            "birth_time": "13:05",
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertTrue(form.cleaned_data["needs_location_lookup"])

    # verify the selected methods and matching house labels appear on the page.
    @patch("astrospect.views.generate_chart_svg", return_value="<svg></svg>")
    @patch("astrospect.views.build_chart_context", return_value={
        "zodiac": "sidereal",
        "house_system": "placidus",
        "ayanamsa": "lahiri",
        "birth_location_known": True,
        "house_data_available": True,
        "planets": [{
            "name": "Sun",
            "sign": "Gemini",
            "degree": 16.35,
            "house": 7,
            "house_sign": "Taurus",
            "house_topic": "partnerships and agreements",
            "essential_dignity": [],
        }],
        "angles": [{
            "name": "Ascendant",
            "sign": "Scorpio",
            "degree": 12.5,
            "house": 1,
            "house_sign": "Scorpio",
            "house_topic": "self, body, and approach",
        }],
    })
    @patch("astrospect.views.calculate_birth_chart", return_value=object())
    def test_selected_methods_are_used_and_displayed(
        self,
        calculate_chart,
        build_context,
        render_svg,
    ):
        response = self.client.post("/chart/", {
            "name": "Princess Diana",
            "birth_month": "7",
            "birth_day": "1",
            "birth_year": "1961",
            "birth_time": "19:45",
            "birthplace": "Park House, Sandringham, Norfolk, England",
            "location_id": "sample-park-house",
            "latitude": "52.8278528",
            "longitude": "0.5059864",
            "birth_timezone": "Europe/London",
            "zodiac_system": "sidereal",
            "house_system": "placidus",
        }, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            calculate_chart.call_args.args[0]["zodiac_system"],
            "sidereal",
        )
        self.assertEqual(
            calculate_chart.call_args.args[0]["house_system"],
            "placidus",
        )
        build_context.assert_called_once_with(
            calculate_chart.return_value,
            True,
            True,
            {},
            zodiac_system="sidereal",
            house_system="placidus",
            ayanamsa="lahiri",
        )
        self.assertContains(response, "Sidereal (Lahiri)")
        self.assertContains(response, "Placidus")
        self.assertContains(
            response,
            "House 7 · Partnerships and agreements (Taurus)",
        )
        self.assertContains(response, "House 1 · Self, body, and approach (Scorpio)")
        self.assertContains(response, "Princess Diana")
        self.assertContains(response, "19:45 BST")
        self.assertContains(
            response,
            "The chart guide uses your selected Sidereal (Lahiri) zodiac and Placidus houses",
        )

    @patch("astrospect.services.urlopen")
    def test_server_birthplace_lookup_resolves_coordinates_and_timezone(self, open_url):
        response = MagicMock()
        response.read.return_value = (
            b'{"results":[{"formatted":"Miami, Florida, United States",'
            b'"place_id":"miami-id","lat":25.77,"lon":-80.19,'
            b'"timezone":{"name":"America/New_York"}}]}'
        )
        open_url.return_value.__enter__.return_value = response
        with patch("astrospect.services.settings.GEOAPIFY_API_KEY", "test-key"):
            result = resolve_birthplace("Miami, Florida")
        self.assertEqual(result["location_id"], "miami-id")
        self.assertEqual(result["birth_timezone"], "America/New_York")
        self.assertEqual(result["latitude"], 25.77)

    @patch("astrospect.views.resolve_birthplace")
    @patch("astrospect.views.generate_chart_svg", return_value="<svg></svg>")
    @patch("astrospect.views.build_chart_context", return_value={
        "birth_location_known": True, "planets": [], "angles": [],
    })
    @patch("astrospect.views.calculate_birth_chart", return_value=object())
    def test_text_autofilled_birthplace_is_resolved_without_suggestion_selection(
        self,
        calculate_chart,
        build_context,
        render_svg,
        resolve,
    ):
        resolve.return_value = {
            "birthplace": "Miami, Florida, United States",
            "location_id": "miami-id",
            "latitude": 25.77,
            "longitude": -80.19,
            "birth_timezone": "America/New_York",
            "has_birth_location": True,
        }
        response = self.client.post("/chart/", {
            "birth_month": "9",
            "birth_day": "22",
            "birth_year": "1997",
            "birthplace": "Miami, Florida",
            "location_id": "",
            "latitude": "",
            "longitude": "",
            "birth_timezone": "",
            "birth_time": "13:05",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        resolve.assert_called_once_with("Miami, Florida")
        self.assertTrue(build_context.call_args.args[2])
        self.assertEqual(
            calculate_chart.call_args.args[0]["birth_timezone"],
            "America/New_York",
        )

    def test_chart_without_birthplace_uses_entered_time_as_utc_and_omits_houses(self):
        context = {
            "birth_location_known": False,
            "planets": [],
            "angles": [],
            "whole_sign_houses": [],
            "daily_sign_changes": {"Moon": ["Gemini", "Cancer"]},
        }
        post_data = {
            "birth_month": "9",
            "birth_day": "22",
            "birth_year": "1997",
            "birthplace": "",
            "location_id": "",
            "latitude": "",
            "longitude": "",
            "birth_timezone": "",
            "birth_time": "13:05",
        }

        with (
            patch("astrospect.views.calculate_daily_sign_changes", return_value={"Moon": ["Gemini", "Cancer"]}) as sign_changes,
            patch("astrospect.views.calculate_birth_chart", return_value=object()) as calculate_chart,
            patch("astrospect.views.build_chart_context", return_value=context) as build_context,
            patch("astrospect.views.generate_chart_svg", return_value="<svg></svg>") as render_svg,
        ):
            response = self.client.post("/chart/", post_data, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["browser_cache_enabled"])
        sign_changes.assert_called_once()
        calculate_chart.assert_called_once()
        self.assertEqual(calculate_chart.call_args.args[1], "UTC")
        self.assertFalse(calculate_chart.call_args.args[0]["has_birth_location"])
        self.assertEqual(
            calculate_chart.call_args.args[0]["birth_time"],
            time(13, 5),
        )
        build_context.assert_called_once_with(
            calculate_chart.return_value,
            True,
            False,
            {"Moon": ["Gemini", "Cancer"]},
            zodiac_system="tropical",
            house_system="whole_sign",
            ayanamsa=None,
        )
        render_svg.assert_called_once_with(
            calculate_chart.return_value,
            show_houses=False,
        )
        self.assertNotIn("saved_chart_id", self.client.session)
        self.assertEqual(
            self.client.session["chart_context"]["daily_sign_changes"]["Moon"],
            ["Gemini", "Cancer"],
        )
        self.assertTrue(build_context.call_args.args[1])
        self.assertContains(response, "Birth time received: 13:05")
        self.assertContains(response, "UTC approximation")
        self.assertNotContains(response, "House not calculated because no birthplace")

    def test_invalid_chart_post_redisplays_form_with_validation_errors(self):
        response = self.client.post(
            "/chart/",
            {
                "birth_month": "2",
                "birth_day": "30",
                "birth_year": "1997",
                "birthplace": "Miami, Florida",
                "location_id": "test-location",
                "latitude": "25.774",
                "longitude": "-80.193",
                "birth_timezone": "America/New_York",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        self.assertContains(response, 'role="alert"')

    @patch("astrospect.views.generate_chart_svg", return_value="<svg>1st House</svg>")
    @patch(
        "astrospect.views.build_chart_context",
        return_value={
            "planets": [
                {
                    "name": "Sun",
                    "sign": "Virgo",
                    "degree": 4.2,
                    "house": 10,
                    "house_sign": "Capricorn",
                    "house_topic": "work, responsibility, and public role",
                    "essential_dignity": ["exalted"],
                    "house_strength": "angular",
                }
            ],
            "angles": [],
        },
    )
    @patch("astrospect.views.calculate_birth_chart", return_value=object())
    def test_chart_page_renders_sign_house_and_dignity(
        self,
        calculate_chart,
        build_context,
        render_svg,
    ):
        response = self.client.post(
            "/chart/",
            {
                "name": "Test",
                "birth_month": "9",
                "birth_day": "22",
                "birth_year": "1997",
                "birthplace": "Miami, Florida",
                "location_id": "test-location",
                "latitude": "25.774",
                "longitude": "-80.193",
                "birth_timezone": "America/New_York",
                "birth_time": "13:05",
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Sun in Virgo")
        self.assertContains(
            response,
            "House 10 · Work, responsibility, and public role (Capricorn)",
        )
        self.assertContains(response, "Exalted")
        self.assertContains(response, "1st House")
        self.assertContains(response, "Birth time received: 13:05")
        calculate_chart.assert_called_once()
        build_context.assert_called_once()
        render_svg.assert_called_once()
        self.assertNotIn("saved_chart_id", self.client.session)
        self.assertContains(response, "Traditional source:")
        self.assertNotContains(response, "Copy private link")

    @patch("astrospect.views.generate_chart_svg", return_value="<svg>chart</svg>")
    @patch(
        "astrospect.views.build_chart_context",
        return_value={"planets": [], "angles": [], "birth_location_known": False},
    )
    @patch("astrospect.views.calculate_birth_chart", return_value=object())
    def test_browser_cache_is_saved_when_checked_without_creating_private_chart(
        self,
        calculate_chart,
        build_context,
        render_svg,
    ):
        response = self.client.post(
            "/chart/",
            {
                "birth_month": "9",
                "birth_day": "22",
                "birth_year": "1997",
                "birth_time": "",
                "save_to_browser": "on",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["browser_cache_enabled"])
        self.assertFalse(SavedChart.objects.exists())
        self.assertContains(response, "Saved in this browser")

    def test_chart_post_redirects_and_get_preserves_session_chart_state(self):
        context = {
            "birth_location_known": False,
            "birth_time_known": True,
            "planets": [],
            "angles": [],
        }
        post_data = {
            "birth_month": "9",
            "birth_day": "22",
            "birth_year": "1997",
            "birthplace": "",
            "location_id": "",
            "latitude": "",
            "longitude": "",
            "birth_timezone": "",
            "birth_time": "13:05",
        }

        with (
            patch("astrospect.views.calculate_daily_sign_changes", return_value={}),
            patch("astrospect.views.calculate_birth_chart", return_value=object()) as calculate_chart,
            patch("astrospect.views.build_chart_context", return_value=context),
            patch("astrospect.views.generate_chart_svg", return_value="<svg>chart</svg>"),
        ):
            post_response = self.client.post("/chart/", post_data)
            self.assertEqual(post_response.status_code, 302)
            self.assertEqual(post_response["Location"], "/chart/")
            calculate_chart.assert_called_once()

            session = self.client.session
            session["chat_history"] = [{"role": "user", "content": "keep this"}]
            session["placement_summaries"] = {"sun": {"summary": "keep this"}}
            session["placement_summary_version"] = PLACEMENT_SUMMARY_VERSION
            session.save()

            chart_response = self.client.get("/chart/")
            self.assertEqual(chart_response.status_code, 200)
            self.assertContains(chart_response, "<svg>chart</svg>")
            refresh_response = self.client.get("/chart/")
            self.assertEqual(refresh_response.status_code, 200)
            self.assertContains(refresh_response, "<svg>chart</svg>")
            calculate_chart.assert_called_once()

        session = self.client.session
        self.assertEqual(
            session["chat_history"],
            [{"role": "user", "content": "keep this"}],
        )
        self.assertEqual(
            session["placement_summaries"],
            {"sun": {"summary": "keep this"}},
        )
        self.assertEqual(
            session["placement_summary_version"],
            PLACEMENT_SUMMARY_VERSION,
        )

    def test_chart_route_offers_automatic_browser_restore_but_form_stays_editable(self):
        chart_response = self.client.get("/chart/")
        form_response = self.client.get("/")

        self.assertEqual(chart_response.status_code, 200)
        self.assertTrue(chart_response.context["auto_restore_chart"])
        self.assertEqual(form_response.status_code, 200)
        self.assertFalse(form_response.context.get("auto_restore_chart", False))

    def test_browser_clear_handler_removes_details_used_by_auto_restore(self):
        session = self.client.session
        session["chart_context"] = {
            "birth_location_known": False,
            "birth_time_known": False,
            "planets": [],
            "angles": [],
        }
        session["chart_svg"] = "<svg></svg>"
        session["browser_cache_enabled"] = True
        session.save()

        chart_response = self.client.get("/chart/")
        self.assertContains(chart_response, "Clear saved chart from this browser")
        self.assertContains(
            chart_response,
            'event.target.closest("#clear-browser-chart")',
        )
        self.assertContains(
            chart_response,
            'localStorage.removeItem("vedic-chart-form-v1")',
        )

        form_response = self.client.get("/")
        self.assertContains(form_response, "localStorage.removeItem(cacheKey)")
        self.assertContains(form_response, "cachedDetails = null")
        self.assertContains(
            form_response,
            "if (autoRestoreChart && cachedDetails) restoreSavedChart();",
        )

    def test_planet_house_note_is_not_repeated_on_each_placement(self):
        from astrospect.views import chart_display_context

        context = chart_display_context(
            {
                "birth_location_known": False,
                "birth_time_known": False,
                "planets": [{
                    "name": "Sun",
                    "sign": "Virgo",
                    "degree": 4.2,
                    "house": None,
                    "house_sign": None,
                    "house_topic": None,
                    "essential_dignity": [],
                }],
                "angles": [],
            },
            "<svg></svg>",
            has_birth_time=False,
        )
        self.assertEqual(context["planet_placements"][0]["house_brief"], "")

    def test_chart_form_defaults_browser_cache_to_enabled_and_offers_clear(self):
        response = self.client.get("/")
        self.assertContains(response, "Save my chart details in this browser")
        self.assertRegex(
            response.content.decode(),
            r'id="save-to-browser" name="save_to_browser"[^>]*checked',
        )
        self.assertContains(response, "Restore chart saved in this browser")
        self.assertContains(response, "Clear chart saved in this browser")

    def test_unchecked_browser_cache_choice_is_preserved_when_form_is_invalid(self):
        response = self.client.post("/chart/", {
            "birth_month": "2",
            "birth_day": "30",
            "birth_year": "1997",
            "save_to_browser": "",
        })

        self.assertEqual(response.status_code, 200)
        self.assertNotRegex(
            response.content.decode(),
            r'id="save-to-browser" name="save_to_browser"[^>]*checked',
        )
