import sys
import types

import app as trustpath
import bot


def test_questions_find_the_right_entry():
    cases = {
        "I lost money after sharing my OTP": "lost_money",
        "i sent money to a fraud": "lost_money",
        "someone asked for my OTP": "otp",
        "how do I change my PIN": "change_pin",
        "how do I send money": "pay",
        "why was my payment paused?": "risk",
        "police say I am under digital arrest": "arrest_call",
        "my phone was stolen": "lost_phone",
        "which stock should I invest in": "advice",
        "मेरे पैसे कट गए": "lost_money",
        "ನನ್ನ ಹಣ ಹೋಗಿದೆ": "lost_money",
    }
    for question, topic in cases.items():
        assert bot.match(question)["topic"] == topic, question
    assert bot.match("what is the weather") is None
    assert bot.match("I went shopping") is None


def test_every_entry_has_all_languages_and_a_valid_screen():
    for e in bot.KB:
        assert all(e[lang] for lang in bot.LANGS), e["topic"]
        assert e["screen"] is None or e["screen"] in bot.SCREENS, e["topic"]


def test_reply_follows_language_and_topic():
    d = bot.reply("anything", "hi", "pay")
    assert d["screen"] == "send" and d["answer"] == bot.TOPICS["pay"]["hi"] and not d["ai"]
    assert bot.reply("hello", "xx")["answer"] == bot.DEFAULT["en"]


def test_digits_are_hidden_before_sending():
    out = bot.redact("pin 1234, card 4111 1111 1111 1111, call 1930, paid 50")
    assert "1234" not in out and "4111" not in out and "1930" in out and "50" in out


def fake_anthropic(monkeypatch, stop_reason="end_turn", error=None):
    sent = []

    def create(**kwargs):
        sent.append(kwargs)
        if error:
            raise error
        return types.SimpleNamespace(stop_reason=stop_reason, content=[types.SimpleNamespace(type="text", text="AI says hi")])

    client = types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(create=create)))
    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=lambda **_: client))
    return sent


def test_ai_answer_is_used_and_remembered(monkeypatch):
    sent = fake_anthropic(monkeypatch)
    history = []
    for _ in range(5):
        d = bot.reply("my OTP is 998877", "en", history=history, use_ai=True)
    assert d["answer"] == "AI says hi" and d["ai"] and d["screen"] == "help"
    assert sent[0]["model"] == bot.MODEL and "998877" not in str(sent)
    assert len(history) == 6


def test_ai_failure_or_refusal_falls_back(monkeypatch):
    for kwargs in ({"error": RuntimeError("offline")}, {"stop_reason": "refusal"}):
        fake_anthropic(monkeypatch, **kwargs)
        d = bot.reply("someone asked for my OTP", use_ai=True)
        assert d["answer"] == bot.TOPICS["otp"]["en"] and not d["ai"]


def test_only_logged_in_users_get_ai_and_only_up_to_the_limit(monkeypatch):
    sent = fake_anthropic(monkeypatch)
    monkeypatch.setattr(bot, "ai_ready", lambda: True)
    monkeypatch.setitem(trustpath.app.config, "TESTING", False)
    monkeypatch.setattr(trustpath, "AI_LIMIT", 1)
    trustpath.AI_USED.clear()
    trustpath.CHATS.clear()
    with trustpath.app.test_client() as c:
        assert not c.post("/api/scam-hub", json={"q": "hello"}).get_json()["ai"]
        with c.session_transaction() as s:
            s["user"] = "someone"
        assert c.post("/api/scam-hub", json={"q": "hello"}).get_json()["ai"]
        assert not c.post("/api/scam-hub", json={"q": "hello"}).get_json()["ai"]
    assert len(sent) == 1
