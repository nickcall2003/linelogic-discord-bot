import os
import asyncio
import logging
from datetime import datetime, timezone, time as dtime, timedelta

import aiohttp
from aiohttp import web
import discord
from discord import app_commands
from discord.ext import commands, tasks

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("linelogic-bot")

# ---------- Config ----------

DISCORD_TOKEN = os.environ["DISCORD_BOT_TOKEN"]
GUILD_ID = int(os.environ["DISCORD_GUILD_ID"])

# TODO: replace with your real FastAPI base URL and swap the paths in each
# fetch_json(...) call below once you send over your actual route list.
LINE_LOGIC_API_BASE = os.environ.get("LINE_LOGIC_API_BASE", "https://api.thelinelogic.com")
LINE_LOGIC_API_KEY = os.environ.get("LINE_LOGIC_API_KEY", "")

WEBHOOK_SHARED_SECRET = os.environ.get("WEBHOOK_SHARED_SECRET", "")
PORT = int(os.environ.get("PORT", "8080"))

# v1 channels only — free tier
CHANNEL_IDS = {
    "daily_model": int(os.environ.get("CHANNEL_DAILY_MODEL", "0")),
    "official_results": int(os.environ.get("CHANNEL_OFFICIAL_RESULTS", "0")),
    # Live per-pick graded feed. Falls back to the results channel so it works
    # the moment it's enabled, without needing a second channel first.
    "graded_results": int(os.environ.get("CHANNEL_GRADED_RESULTS")
                          or os.environ.get("CHANNEL_OFFICIAL_RESULTS") or "0"),
    # nightly ATP/WTA summary; falls back to the daily-model channel if unset
    "tennis_digest": int(os.environ.get("CHANNEL_TENNIS_DIGEST")
                         or os.environ.get("CHANNEL_DAILY_MODEL") or "0"),
}

WELCOME_CHANNEL_ID = int(os.environ.get("CHANNEL_WELCOME", "0"))
BOT_LOGS_CHANNEL_ID = int(os.environ.get("CHANNEL_BOT_LOGS", "0"))
VERIFIED_ROLE_ID = int(os.environ.get("VERIFIED_ROLE_ID", "0"))
TICKETS_CHANNEL_ID = int(os.environ.get("CHANNEL_TICKETS", "0"))
EDGE_ALERTS_CHANNEL_ID = int(os.environ.get("CHANNEL_WHALE_ALERTS") or os.environ.get("CHANNEL_EDGE_ALERTS") or "0")
SLIPS_CHANNEL_ID = int(os.environ.get("CHANNEL_SLIPS", "0"))
# Personal lookups reply privately so they don't flood chat. Anything listed in
# PUBLIC_COMMANDS replies visibly instead (comma-separated command names).
PUBLIC_COMMANDS = {
    c.strip().lower()
    for c in os.environ.get("PUBLIC_COMMANDS", "today,record,room,cappers,tournament,ladder").split(",")
    if c.strip()
}


def is_private(cmd: str) -> bool:
    """True when this command should reply only to the person who ran it."""
    return cmd.lower() not in PUBLIC_COMMANDS


async def _reply(interaction, cmd: str, *args, **kwargs):
    """followup.send that respects the public/private setting for this command."""
    kwargs.setdefault("ephemeral", is_private(cmd))
    return await interaction.followup.send(*args, **kwargs)
WEBSITE_UPDATES_CHANNEL_ID = int(os.environ.get("CHANNEL_WEBSITE_UPDATES", "0"))
OWNER_USER_ID = int(os.environ.get("OWNER_USER_ID", "0"))

# AI explain layer. Dormant until your backend has the /api/explain route live
# (which is where the LLM key lives — the bot never calls an LLM directly, it just
# asks your backend). Flip to "1" once that endpoint is deployed.
AI_EXPLAIN_ENABLED = os.environ.get("AI_EXPLAIN_ENABLED", "0").strip() == "1"

# Notify role IDs — bot @-mentions these when posting, instead of pinging everyone.
# Right-click each role in Server Settings -> Roles -> Copy Role ID.
NOTIFY_ROLE_IDS = {
    "mlb": int(os.environ.get("ROLE_MLB_ALERTS", "0")),
    "nba": int(os.environ.get("ROLE_NBA_ALERTS", "0")),
    "nfl": int(os.environ.get("ROLE_NFL_ALERTS", "0")),
    "nhl": int(os.environ.get("ROLE_NHL_ALERTS", "0")),
    "ncaaf": int(os.environ.get("ROLE_NCAAF_ALERTS", "0")),  # College Football
    "ncaab": int(os.environ.get("ROLE_NCAAB_ALERTS", "0")),  # College Basketball
    "wnba": int(os.environ.get("ROLE_WNBA_ALERTS", "0")),
    "tennis": int(os.environ.get("ROLE_TENNIS_ALERTS", "0")),
    "soccer": int(os.environ.get("ROLE_SOCCER_ALERTS", "0")),
    "ufc": int(os.environ.get("ROLE_UFC_ALERTS", "0")),
    "stocks": int(os.environ.get("ROLE_STOCK_ALERTS", "0")),
    "line_movement": int(os.environ.get("ROLE_LINE_MOVEMENT_ALERTS", "0")),
    "ladder": int(os.environ.get("ROLE_LADDER_ALERTS", "0")),
    "whale": int(os.environ.get("ROLE_WHALE_ALERTS", "0")),
}

BRAND_COLOR = int(os.environ.get("BRAND_COLOR_HEX", "2B6CB0"), 16)

# ---------- Line Logic embed color system ----------
# One palette, used everywhere, so every embed reads at a glance by its rail
# color. Overridable via env if you ever rebrand, but the defaults match the
# site's receipt aesthetic. Scheme: green=win/positive, red=loss/negative,
# cyan=live edge/alert, gold=recap & marquee, amber=priced-no-edge, grey=neutral.
class LL:
    WIN    = int(os.environ.get("LL_COLOR_WIN",    "2ECC71"), 16)  # green
    LOSS   = int(os.environ.get("LL_COLOR_LOSS",   "E74C3C"), 16)  # red
    LIVE   = int(os.environ.get("LL_COLOR_LIVE",   "00D4E6"), 16)  # cyan — live edge/alert
    RECAP  = int(os.environ.get("LL_COLOR_RECAP",  "E8B23A"), 16)  # gold — daily recap/marquee
    EDGE   = int(os.environ.get("LL_COLOR_EDGE",   "2ECC71"), 16)  # green — there's an edge
    NOEDGE = int(os.environ.get("LL_COLOR_NOEDGE", "E67E22"), 16)  # amber — priced, no edge
    NEUTRAL = int(os.environ.get("LL_COLOR_NEUTRAL", "5A6472"), 16)  # slate grey
    INFO   = BRAND_COLOR                                            # brand blue — info/help

    @staticmethod
    def for_result(result):
        """Map a settled result string to a color."""
        r = (result or "").lower()
        if r in ("win", "won", "w"):
            return LL.WIN
        if r in ("loss", "lost", "l"):
            return LL.LOSS
        if r in ("push", "void", "refund"):
            return LL.NEUTRAL
        return LL.LIVE  # pending / live

    @staticmethod
    def for_units(u):
        try:
            return LL.WIN if float(u) >= 0 else LL.LOSS
        except (TypeError, ValueError):
            return LL.NEUTRAL

# --- Premium / Whop — NOT active in v1. Leave these unset until you're ready. ---
# When you do activate: set PREMIUM_ROLE_ID, uncomment the /premium/webhook route
# near the bottom, and enable Whop's native Discord role sync (no code needed
# on your end for the actual billing — Whop handles grant/revoke itself; the
# webhook below is only a fallback if you ever want custom control).
PREMIUM_ROLE_ID = int(os.environ.get("PREMIUM_ROLE_ID", "0"))

intents = discord.Intents.default()
intents.members = True
bot = commands.Bot(command_prefix="!", intents=intents)




# ---------------------------------------------------------------------------
# Command usage tracking
# ---------------------------------------------------------------------------
# You can't fix "spammed commands cost me money" without knowing WHICH commands
# and how often. This records every invocation, flags the ones that hit the LLM
# backend (the expensive ones), and counts errors separately (a mistyped or
# failed command still cost a round trip). Persisted to disk so a redeploy
# doesn't wipe the picture. Read it with /botusage.
import json as _json
from collections import defaultdict as _dd

# Commands whose backend route calls the LLM — these are what actually cost you.
_AI_COMMANDS = {"explain", "why", "sources", "confidence", "tweet", "writeup", "model"}
_USAGE_PATH = os.environ.get("USAGE_STATS_PATH", "usage_stats.json")
_usage = {"commands": _dd(int), "ai_calls": _dd(int), "errors": _dd(int),
          "by_user": _dd(int), "since": None}


def _usage_load():
    global _usage
    try:
        with open(_USAGE_PATH) as f:
            d = _json.load(f)
        _usage["commands"] = _dd(int, d.get("commands", {}))
        _usage["ai_calls"] = _dd(int, d.get("ai_calls", {}))
        _usage["errors"] = _dd(int, d.get("errors", {}))
        _usage["by_user"] = _dd(int, d.get("by_user", {}))
        _usage["since"] = d.get("since")
    except Exception:
        pass
    if not _usage["since"]:
        _usage["since"] = now_utc().isoformat()


def _usage_save():
    try:
        with open(_USAGE_PATH, "w") as f:
            _json.dump({k: dict(v) if isinstance(v, dict) else v
                        for k, v in _usage.items()}, f)
    except Exception:
        pass


def _usage_record(cmd, user_id, errored=False):
    _usage["commands"][cmd] += 1
    if cmd in _AI_COMMANDS:
        _usage["ai_calls"][cmd] += 1
    if errored:
        _usage["errors"][cmd] += 1
    if user_id:
        _usage["by_user"][str(user_id)] += 1
    # save periodically rather than every call
    if sum(_usage["commands"].values()) % 10 == 0:
        _usage_save()


@bot.event
async def on_app_command_completion(interaction, command):
    """Fires once per SUCCESSFUL slash command — the clean place to count usage
    without editing all 30 command bodies."""
    try:
        _usage_record(command.name, getattr(interaction.user, "id", None))
    except Exception:
        pass


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error):
    """Global slash-command error handler.

    Without this, a cooldown (or any check failure) surfaces to the user as
    "the application did not respond" — which looks like the bot is broken.
    Cooldowns exist to protect the odds-API quota: a few users spamming
    /track or /model can burn through SGO's free tier and The Odds API
    credits in minutes, which is exactly what caused the 429 backoffs."""
    # record the failed invocation — a mistyped/failed command still cost a
    # round trip, and separating errors shows which commands confuse people
    try:
        cmd = interaction.command.name if interaction.command else "unknown"
        _usage_record(cmd, getattr(interaction.user, "id", None), errored=True)
    except Exception:
        pass
    try:
        if isinstance(error, app_commands.CommandOnCooldown):
            secs = int(error.retry_after) + 1
            msg = (f"⏳ Easy — that command is rate-limited to protect our odds "
                   f"feed. Try again in **{secs}s**.")
        elif isinstance(error, app_commands.MissingPermissions):
            msg = "🔒 That command is staff-only."
        else:
            log.exception("slash command error: %s", error)
            msg = ("Something went wrong running that. It's been logged — "
                   "try again in a moment.")
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except Exception:
        log.exception("error handler itself failed")

# Tappable dropdown of the sports your backend supports (from SPORT_SEASON in
# your main.py). Discord shows these as buttons/menu on mobile — no typing, no
# typos, and no invalid sports reaching the API. Add/remove a line here if your
# supported sports change. (Max 25 choices; we're well under.)
SPORT_CHOICES = [
    app_commands.Choice(name="MLB", value="mlb"),
    app_commands.Choice(name="NBA", value="nba"),
    app_commands.Choice(name="NFL", value="nfl"),
    app_commands.Choice(name="NHL", value="nhl"),
    app_commands.Choice(name="WNBA", value="wnba"),
    app_commands.Choice(name="Tennis", value="tennis"),
    app_commands.Choice(name="Soccer", value="soccer"),
    app_commands.Choice(name="UFC", value="ufc"),
    app_commands.Choice(name="NCAA Football", value="ncaaf"),
    app_commands.Choice(name="NCAA Basketball", value="ncaab"),
    app_commands.Choice(name="NCAA Baseball", value="ncaabb"),
]

# Props only exist for these sports in your backend (/api/{sport}/props/... and
# /api/mlb/props/...). Keep this list in sync with team_props()/mlb_props().
PROP_SPORT_CHOICES = [
    app_commands.Choice(name="MLB", value="mlb"),
    app_commands.Choice(name="NBA", value="nba"),
    app_commands.Choice(name="WNBA", value="wnba"),
    app_commands.Choice(name="NFL", value="nfl"),
]


# ---------- Helpers ----------

async def fetch_json(session: aiohttp.ClientSession, path: str, params: dict | None = None, timeout: int = 10):
    url = f"{LINE_LOGIC_API_BASE}{path}"
    headers = {"Authorization": f"Bearer {LINE_LOGIC_API_KEY}"} if LINE_LOGIC_API_KEY else {}
    async with session.get(url, params=params, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
        resp.raise_for_status()
        return await resp.json()


async def post_json(session: aiohttp.ClientSession, path: str, body: dict | None = None, timeout: int = 15):
    url = f"{LINE_LOGIC_API_BASE}{path}"
    headers = {"Authorization": f"Bearer {LINE_LOGIC_API_KEY}"} if LINE_LOGIC_API_KEY else {}
    async with session.post(url, json=body or {}, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
        resp.raise_for_status()
        return await resp.json()


def now_utc():
    return datetime.now(timezone.utc)


def role_mention(sport_key: str) -> str | None:
    role_id = NOTIFY_ROLE_IDS.get(sport_key)
    return f"<@&{role_id}>" if role_id else None


# ---------- Daily auto-post ----------
# Posts the day's card to #daily-model on a schedule. Runs entirely from the bot
# (no backend webhook needed) so there's one place to look when something breaks.

DAILY_POST_HOUR_UTC = int(os.environ.get("DAILY_POST_HOUR_UTC", "15"))   # 15:00 UTC ≈ 10am CT
DAILY_MIN_EDGE = float(os.environ.get("DAILY_MIN_EDGE", "3"))           # % edge to qualify
DAILY_MAX_PLAYS = int(os.environ.get("DAILY_MAX_PLAYS", "5"))
DAILY_POST_ENABLED = os.environ.get("DAILY_POST_ENABLED", "1") == "1"

SPORT_LABEL_MAP = {
    "mlb": ("⚾", "Baseball", "games"), "nba": ("🏀", "Basketball", "games"),
    "wnba": ("👟", "WNBA", "games"), "nfl": ("🏈", "Football", "games"),
    "nhl": ("🏒", "Hockey", "games"), "ncaaf": ("🏟️", "College Football", "games"),
    "ncaab": ("🎓", "College Basketball", "games"), "soccer": ("⚽", "Soccer", "matches"),
    "tennis": ("🎾", "Tennis", "matches"), "ufc": ("🥊", "UFC", "fights"),
    "golf": ("⛳", "Golf", "events"),
}


async def build_daily_card():
    """Returns (embed, mention_string). Always returns an embed — if the model
    found no qualifying edges we say so plainly rather than posting nothing."""
    async with aiohttp.ClientSession() as session:
        slate = {}
        try:
            slate = await fetch_json(session, "/api/slate", timeout=25)
        except Exception:
            log.warning("daily card: slate fetch failed")
        # The card shows the OFFICIAL plays (the ones locked on the site's
        # Today's Plays and graded at their posted price), so Discord and the
        # website never disagree about what "the play" is.
        official = None
        try:
            official = await fetch_json(session, "/api/plays",
                                        params={"date": _ct_today().isoformat()}, timeout=25)
        except Exception:
            log.warning("daily card: /api/plays fetch failed")
        data = {}
        if official is None:
            try:
                data = await fetch_json(session, "/api/picks/quick", timeout=40)
            except Exception:
                # Board fetch failed (slow enrichment or backend hiccup). If we at
                # least have the slate, still post something useful rather than
                # skipping the day entirely.
                log.warning("daily card: picks fetch failed; falling back to slate only")
                if not slate:
                    return None, None

    pro_n = 0
    if official is not None:
        pend = [p for p in (official.get("plays") or []) if not p.get("result")]
        if official.get("paywall"):
            # Line Logic Pro: the public card shows the free play only
            pro_n = sum(1 for p in pend if p.get("locked") or not p.get("free_play"))
            pend = [p for p in pend if p.get("free_play") and not p.get("locked")]
        edges = [dict(p, market_odds=p.get("price")) for p in pend if not p.get("locked")]
    else:
        picks = data.get("picks", []) or []
        edges = [p for p in picks
                 if isinstance(p.get("edge_pct"), (int, float))
                 and p["edge_pct"] >= DAILY_MIN_EDGE
                 and p.get("market_odds") is not None]
    edges.sort(key=lambda p: p.get("edge_pct") or 0, reverse=True)
    edges = edges[:DAILY_MAX_PLAYS]

    counts = (slate.get("counts") or {})
    slate_bits = []
    for key, (emoji, label, unit) in SPORT_LABEL_MAP.items():
        n = counts.get(key, 0)
        if n:
            slate_bits.append(f"{emoji} {label}: **{n}** {unit}")

    if edges:
        embed = discord.Embed(
            title="📈 Today's Line Logic Model",
            description=("Today's free play, locked and graded at this price. Line Logic Pro gets every play the "
                         "moment it posts." if (official is not None and official.get("paywall")) else
                         f"{len(edges)} official play{'s' if len(edges) != 1 else ''} posted so far today, locked and "
                         f"graded at these prices. More post through the day as the model finds them."
                         if official is not None else
                         f"Top {len(edges)} value play{'s' if len(edges) != 1 else ''} the model found today."),
            color=LL.RECAP,
            timestamp=now_utc(),
        )
        for p in edges:
            prob_pct = round((p.get("prob") or 0) * 100)
            edge = p.get("edge_pct") or 0
            extra = ""
            if official is not None:
                pt = _playable_txt(p)
                st = p.get("stake_u")
                extra = (f" • {st:g}u" if isinstance(st, (int, float)) else "") + (f" • playable to **{pt}**" if pt else "")
            embed.add_field(
                name=f"{p.get('pick','—')}  ({str(p.get('sport','')).upper()})",
                value=(f"{p.get('match','')}\n"
                       f"Model: **{prob_pct}%** • Market: {_fmt_odds(p.get('market_odds'))} "
                       f"• Edge: **+{edge:.1f}%**{extra}"),
                inline=False,
            )
    else:
        embed = discord.Embed(
            title="📈 Today's Line Logic Model",
            description=((f"{pro_n} Line Logic Pro play{'s' if pro_n != 1 else ''} posted so far today. Each one "
                          "unlocks in the plays channel when its game ends.") if pro_n else
                         "No official plays posted yet today. The model only posts when it finds a real edge "
                         "at a real price, and they land in the alerts channel the moment it does. "
                         "No play is better than a bad play."),
            color=BRAND_COLOR,
            timestamp=now_utc(),
        )

    if pro_n:
        embed.add_field(name=f"🔒 {pro_n} more Line Logic Pro play{'s' if pro_n != 1 else ''}",
                        value=f"Each one unlocks in the plays channel when its game ends. Every play, live: {PRO_URL}",
                        inline=False)
    if slate_bits:
        embed.add_field(name="On the board today", value="\n".join(slate_bits), inline=False)
    embed.add_field(
        name="Want the reasoning?",
        value="`/why [team]` for the model's logic • `/model [team]` for any team's read",
        inline=False,
    )
    embed.set_footer(text="Value plays, not guarantees • thelinelogic.com")

    mentions = []
    seen = set()
    for p in edges:
        sp = str(p.get("sport", "")).lower()
        if sp and sp not in seen:
            m = role_mention(sp)
            if m:
                mentions.append(m)
            seen.add(sp)
    return embed, (" ".join(mentions) if mentions else None)


async def post_daily_card() -> tuple[bool, str]:
    """Returns (ok, reason). Reason is surfaced to staff so failures are obvious."""
    channel_id = CHANNEL_IDS.get("daily_model")
    if not channel_id:
        return False, "CHANNEL_DAILY_MODEL isn't set in the bot's environment."
    channel = bot.get_channel(channel_id)
    if channel is None:
        # not in cache — fetch it directly (also surfaces permission problems)
        try:
            channel = await bot.fetch_channel(channel_id)
        except discord.Forbidden:
            return False, f"No access to channel `{channel_id}` — check LineBot's View Channel / Send Messages permission there."
        except discord.NotFound:
            return False, f"Channel `{channel_id}` doesn't exist — is CHANNEL_DAILY_MODEL the right ID?"
        except Exception as e:
            return False, f"Couldn't load channel `{channel_id}`: {e}"
    embed, mentions = await build_daily_card()
    if embed is None:
        return False, "Couldn't reach the model (the /api/picks/quick call failed)."
    try:
        await channel.send(content=mentions or None, embed=embed)
    except discord.Forbidden:
        return False, f"Can't post in <#{channel_id}> — LineBot needs Send Messages + Embed Links there."
    except Exception as e:
        return False, f"Send failed: {e}"
    await bot_log("Posted the daily model card.")
    return True, "posted"


@tasks.loop(time=dtime(hour=DAILY_POST_HOUR_UTC, minute=0, tzinfo=timezone.utc))
async def daily_post_loop():
    if not DAILY_POST_ENABLED:
        return
    try:
        ok, reason = await post_daily_card()
        if not ok:
            log.warning("daily post skipped: %s", reason)
            await bot_log(f"Daily post skipped — {reason}")
    except Exception:
        log.exception("daily post loop failed")


@daily_post_loop.before_loop
async def _before_daily_post():
    await bot.wait_until_ready()


# ---------- Weekly capper leaderboard + Top Capper role ----------

WEEKLY_POST_HOUR_UTC = int(os.environ.get("WEEKLY_POST_HOUR_UTC", "16"))  # ~11am CT
WEEKLY_POST_WEEKDAY = int(os.environ.get("WEEKLY_POST_WEEKDAY", "0"))     # 0=Monday
TOP_CAPPER_ROLE_ID = int(os.environ.get("TOP_CAPPER_ROLE_ID", "0"))
CAPPER_CHANNEL_ID = int(os.environ.get("CHANNEL_CAPPERS", "0"))
WEEKLY_POST_ENABLED = os.environ.get("WEEKLY_POST_ENABLED", "1") == "1"


async def _sync_top_capper_role(top_user_id: str | None):
    """Give the Top Capper role to the current leader, remove it from everyone
    else. Silently does nothing if TOP_CAPPER_ROLE_ID isn't configured."""
    if not TOP_CAPPER_ROLE_ID or not top_user_id:
        return
    guild = bot.get_guild(GUILD_ID)
    if guild is None:
        return
    role = guild.get_role(TOP_CAPPER_ROLE_ID)
    if role is None:
        log.warning("top capper: role %s not found", TOP_CAPPER_ROLE_ID)
        return
    try:
        for member in list(role.members):
            if str(member.id) != str(top_user_id):
                await member.remove_roles(role, reason="No longer top capper")
        winner = guild.get_member(int(top_user_id))
        if winner and role not in winner.roles:
            await winner.add_roles(role, reason="Top capper this week")
    except discord.Forbidden:
        log.warning("top capper: missing Manage Roles or role is above LineBot")
    except Exception:
        log.exception("top capper role sync failed")


async def post_capper_leaderboard() -> tuple[bool, str]:
    channel_id = CAPPER_CHANNEL_ID
    if not channel_id:
        return False, ("CHANNEL_CAPPERS isn't set — the leaderboard posts to its own "
                       "channel, so set that variable to the capper channel ID.")
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except Exception as e:
            return False, f"Couldn't load channel `{channel_id}`: {e}"

    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/capper/leaderboard",
                                    params={"sort": "units"}, timeout=25)
        except Exception:
            log.exception("weekly leaderboard fetch failed")
            return False, "Couldn't reach the leaderboard."

    cappers = data.get("cappers", []) or []
    if not cappers:
        building = data.get("building", 0)
        embed = discord.Embed(
            title="🏆 Capper Leaderboard",
            description=("No graded records yet this week. Track your plays with "
                         "`/track [team]` and you'll show up here once they settle."
                         + (f"\n\n{building} capper{'s' if building != 1 else ''} building a record."
                            if building else "")),
            color=BRAND_COLOR, timestamp=now_utc(),
        )
        await channel.send(embed=embed)
        return True, "posted (empty)"

    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, c in enumerate(cappers[:10]):
        rank = medals[i] if i < 3 else f"**{i+1}.**"
        u = c.get("units_pl", 0)
        roi = c.get("roi_pct")
        roi_s = f" · {roi:+.1f}% ROI" if isinstance(roi, (int, float)) else ""
        lines.append(f"{rank} **{c.get('username','capper')}** — {u:+.2f}u ({c.get('record','0-0')}){roi_s}")

    embed = discord.Embed(
        title="🏆 Capper Leaderboard",
        description="\n".join(lines),
        color=BRAND_COLOR, timestamp=now_utc(),
    )
    leader = cappers[0]
    embed.add_field(
        name="Leader",
        value=f"**{leader.get('username','capper')}** — {leader.get('units_pl',0):+.2f}u",
        inline=False,
    )
    embed.add_field(name="Track your own", value="`/track [team]` • `/mystats`", inline=False)
    embed.set_footer(text="Ranked by units won • Line Logic")
    await channel.send(embed=embed)
    # the room's combined record posts alongside the individual leaderboard
    room = await build_room_embed(7)
    if room is not None:
        try:
            await channel.send(embed=room)
        except Exception:
            log.warning("room embed send failed")
    await _sync_top_capper_role(leader.get("user_id"))
    return True, "posted"


@tasks.loop(time=dtime(hour=WEEKLY_POST_HOUR_UTC, minute=0, tzinfo=timezone.utc))
async def weekly_capper_loop():
    if not WEEKLY_POST_ENABLED:
        return
    if datetime.now(timezone.utc).weekday() != WEEKLY_POST_WEEKDAY:
        return
    try:
        ok, reason = await post_capper_leaderboard()
        if not ok:
            log.warning("weekly leaderboard skipped: %s", reason)
    except Exception:
        log.exception("weekly leaderboard loop failed")


@weekly_capper_loop.before_loop
async def _before_weekly_capper():
    await bot.wait_until_ready()


# ---------- Ladder Challenge daily post ----------

LADDER_POST_ENABLED = os.environ.get("LADDER_POST_ENABLED", "1") == "1"
LADDER_POST_HOUR_UTC = int(os.environ.get("LADDER_POST_HOUR_UTC", "15"))
LADDER_CHANNEL_ID = int(os.environ.get("CHANNEL_LADDER", "0"))


async def build_ladder_embed():
    """Returns (embed, mention) for the Ladder Challenge, or (None, None)."""
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/ladder/status",
                                    params={"history": 5}, timeout=25)
        except Exception:
            log.exception("ladder status fetch failed")
            return None, None

    st = data.get("state") or {}
    leg = data.get("current_leg") or {}
    hist = data.get("history") or []

    rung = st.get("rung", 1)
    bankroll = st.get("bankroll", 0)
    attempt = st.get("attempt", 1)

    embed = discord.Embed(
        title="🪜 The Ladder Challenge",
        description=(f"**Rung {rung} of 10** · Bankroll **${bankroll:,.2f}** · Run #{attempt}\n"
                     "Roll a $10 bankroll through 10 straight winners. One loss resets to rung 1."),
        color=BRAND_COLOR,
        timestamp=now_utc(),
    )

    if leg:
        odds_s = _fmt_odds(leg.get("odds"))
        edge = leg.get("edge_pct")
        edge_s = f" • Edge: **+{edge:.1f}%**" if isinstance(edge, (int, float)) else ""
        embed.add_field(
            name=f"Today's Leg — Rung {leg.get('rung', rung)}",
            value=(f"**{leg.get('pick','—')}** ({str(leg.get('sport','')).upper()})\n"
                   f"Risk **${leg.get('stake',0):,.2f}** at {odds_s} "
                   f"to return **${leg.get('to_return',0):,.2f}**{edge_s}"),
            inline=False,
        )
    else:
        embed.add_field(
            name="Today's Leg",
            value="Not posted yet — check back once the model locks today's pick.",
            inline=False,
        )

    if hist:
        marks = []
        for h in hist[:5]:
            r = (h.get("result") or "").lower()
            marks.append("🟢" if r == "win" else "🔴" if r == "loss" else "⚪")
        embed.add_field(name="Last 5 legs", value=" ".join(marks), inline=True)

    best_r = st.get("best_rung_ever")
    if best_r:
        embed.add_field(
            name="Best run",
            value=f"Rung {best_r} · ${st.get('best_bankroll_ever', 0):,.2f}",
            inline=True,
        )
    if st.get("completed_runs"):
        embed.add_field(name="Completed runs", value=str(st["completed_runs"]), inline=True)

    embed.set_footer(text="One bet at a time • not a guarantee • thelinelogic.com")

    # The ladder has its own opt-in role so it doesn't double-ping sport followers
    mention = role_mention("ladder")
    return embed, mention


async def post_ladder_card() -> tuple[bool, str]:
    channel_id = LADDER_CHANNEL_ID
    if not channel_id:
        return False, ("CHANNEL_LADDER isn't set — the ladder posts to its own "
                       "channel, so set that variable to the Ladder Challenge channel ID.")
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except Exception as e:
            return False, f"Couldn't load channel `{channel_id}`: {e}"
    embed, mention = await build_ladder_embed()
    if embed is None:
        return False, "Couldn't reach the ladder status endpoint."
    try:
        await channel.send(content=mention or None, embed=embed)
    except discord.Forbidden:
        return False, f"Can't post in <#{channel_id}> — needs Send Messages + Embed Links."
    except Exception as e:
        return False, f"Send failed: {e}"
    return True, "posted"


@tasks.loop(time=dtime(hour=LADDER_POST_HOUR_UTC, minute=10, tzinfo=timezone.utc))
async def ladder_post_loop():
    if not LADDER_POST_ENABLED:
        return
    try:
        ok, reason = await post_ladder_card()
        if not ok:
            log.warning("ladder post skipped: %s", reason)
    except Exception:
        log.exception("ladder post loop failed")


@ladder_post_loop.before_loop
async def _before_ladder_post():
    await bot.wait_until_ready()


# ---------- Official results recap ----------
# PickResult stores game refs, not team names, so the recap is an honest
# aggregate (record / units / ROI per sport) rather than a game-by-game list.

RESULTS_POST_ENABLED = os.environ.get("RESULTS_POST_ENABLED", "1") == "1"
RESULTS_POST_HOUR_UTC = int(os.environ.get("RESULTS_POST_HOUR_UTC", "14"))  # ~9am CT


def _fmt_odds(o) -> str:
    try:
        o = int(o)
    except Exception:
        return ""
    return "EVEN" if abs(o) == 100 else (f"+{o}" if o > 0 else f"\u2212{abs(o)}")


async def build_results_embed(days: int = 1):
    """Official results recap: yesterday's posted plays, the all-time posted
    record, and the model records shown apart (they measure the model, not bets).

    Reads the same feeds as the site: /api/results/recent (every posted play,
    graded at the posted line, price and stake), /api/plays for the all-time
    posted record and /api/perf/summary for the model records. It used to read
    /api/accuracy, the straight-up model accuracy across every game, which
    showed numbers (e.g. 18-2 college basketball) the posted record never had."""
    async with aiohttp.ClientSession() as session:
        try:
            feed = await fetch_json(session, "/api/results/recent", params={"days": 4}, timeout=30)
        except Exception:
            log.exception("results recap fetch failed")
            return None
        rec = {}
        try:
            rec = (await fetch_json(session, "/api/plays", timeout=25)).get("record") or {}
        except Exception:
            log.warning("results recap: /api/plays fetch failed")
        groups = {}
        try:
            groups = (await fetch_json(session, "/api/perf/summary", timeout=25)).get("groups") or {}
        except Exception:
            log.warning("results recap: /api/perf/summary fetch failed")

    # The slate this recap covers: yesterday in Central time (the morning post),
    # else the most recent finished slate before today.
    ct_today = (now_utc() - timedelta(hours=6)).date()
    want = (ct_today - timedelta(days=days)).isoformat()
    slates = [d for d in (feed.get("days") or []) if str(d.get("date")) < ct_today.isoformat()]
    slate = next((d for d in slates if d.get("date") == want), slates[0] if slates else None)

    units = (slate or {}).get("units")
    embed = discord.Embed(
        title="\U0001F4CA Official Results",
        description=("Every posted play, graded at the line, price and stake it was posted at. "
                     "Wins and losses both count, nothing deleted."),
        color=(LL.for_units(units) if isinstance(units, (int, float)) else LL.RECAP),
        timestamp=now_utc(),
    )

    if slate and slate.get("picks"):
        try:
            lab = datetime.strptime(slate["date"], "%Y-%m-%d").strftime("%a, %b %-d")
        except Exception:
            lab = slate.get("date")
        val = f"**{slate.get('record')}** \u00b7 **{units:+.2f}u**"
        if isinstance(slate.get("roi_pct"), (int, float)):
            val += f" \u00b7 {slate['roi_pct']:+.1f}% ROI"
        embed.add_field(name=f"\U0001F5D3\uFE0F {lab}", value=val, inline=False)
        # every play on the slate, so the recap is checkable line by line
        rows = []
        for p in slate["picks"][:15]:
            ic = {"win": "\u2705", "loss": "\u274C", "push": "\u2796"}.get(p.get("result"), "\u2022")
            st = p.get("stake")
            st_txt = f"{st:g}u" if isinstance(st, (int, float)) else ""
            rows.append(f"{ic} {p.get('pick','')} {_fmt_odds(p.get('odds'))} \u00b7 "
                        f"{(p.get('sport') or '').upper()} \u00b7 {st_txt} \u00b7 {p.get('units', 0):+.2f}u")
        if len(slate["picks"]) > 15:
            rows.append(f"+{len(slate['picks']) - 15} more on the site")
        embed.add_field(name="Every posted play", value="\n".join(rows)[:1024], inline=False)
        # by sport, from the same plays
        by = {}
        for p in slate["picks"]:
            b = by.setdefault(p.get("sport") or "", [0, 0, 0, 0.0])
            b[0] += p.get("result") == "win"; b[1] += p.get("result") == "loss"
            b[2] += p.get("result") == "push"; b[3] += p.get("units") or 0
        lines = []
        for sp, b in sorted(by.items(), key=lambda kv: kv[1][3], reverse=True):
            emoji, label, _ = SPORT_LABEL_MAP.get(sp, ("", sp.upper(), ""))
            lines.append(f"{emoji} **{label}** \u2014 {b[0]}-{b[1]}" + (f"-{b[2]}" if b[2] else "") +
                         f" \u00b7 {b[3]:+.2f}u")
        if len(lines) > 1:
            embed.add_field(name="By sport", value="\n".join(lines[:8]), inline=False)
    else:
        embed.add_field(name="\U0001F5D3\uFE0F Yesterday", value="No posted plays settled.", inline=False)

    if rec and (rec.get("w") or rec.get("l")):
        val = (f"**{rec['w']}-{rec['l']}" + (f"-{rec['pushes']}" if rec.get("pushes") else "") +
               f"** \u00b7 **{(rec.get('units') or 0):+.2f}u**")
        if isinstance(rec.get("roi_pct"), (int, float)):
            val += f" \u00b7 {rec['roi_pct']:+.1f}% ROI"
        if isinstance(rec.get("beat_close_pct"), (int, float)) and rec.get("clv_n"):
            val += f"\nBeat the closing line on {rec['beat_close_pct']:g}% of {rec['clv_n']}"
        embed.add_field(name="\U0001F4C8 Posted plays, all-time", value=val, inline=False)

    mod = []
    for k, lab in (("S", "Spreads, every game vs the opener"), ("M", "+EV moneylines")):
        g = groups.get(k) or {}
        if g.get("w") or g.get("l"):
            mod.append(f"{lab}: {g['w']}-{g['l']} \u00b7 {g.get('units', 0):+.2f}u")
    if mod:
        embed.add_field(name="\U0001F9E0 Model records (measure the model, not bets)",
                        value="\n".join(mod), inline=False)

    embed.set_footer(text="Every result, filterable \u2022 thelinelogic.com/#record")
    return embed


# ---------------------------------------------------------------------------
# Nightly tennis digest
# ---------------------------------------------------------------------------
# The whale alerts are real-time and event-driven — they fire the moment an edge
# crosses the board, which is the point. This is the complement: one scheduled
# post at midnight CT with every tennis play for the day, so the tennis-following
# members get a predictable daily summary instead of only catching whatever
# happened to alert while they were watching. Tour filter matches the site — the
# headline tours only, since Challenger/ITF lines are the noise we just stopped
# alerting on.
TENNIS_DIGEST_ENABLED = os.environ.get("TENNIS_DIGEST_ENABLED", "1") == "1"
TENNIS_DIGEST_HOUR_UTC = int(os.environ.get("TENNIS_DIGEST_HOUR_UTC", "6"))  # 6 UTC = 12am CT
TENNIS_DIGEST_TOURS = {
    t.strip().upper()
    for t in os.environ.get("TENNIS_DIGEST_TOURS", "ATP,WTA").split(",")
    if t.strip()
}


async def build_tennis_digest():
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/picks/quick",
                                    params={"sport": "tennis"}, timeout=25)
        except Exception:
            log.warning("tennis digest: board fetch failed")
            return None
    plays = []
    for p in (data.get("picks") or []):
        if p.get("sport") != "tennis":
            continue
        tier = str(p.get("tier") or "").strip().upper()
        # only the counted tours, and skip matches already underway
        if TENNIS_DIGEST_TOURS and tier and tier not in TENNIS_DIGEST_TOURS:
            continue
        if _already_started(p):
            continue
        if p.get("edge_pct") is None or p.get("market_odds") is None:
            continue
        plays.append(p)
    if not plays:
        return None
    plays.sort(key=lambda x: x.get("edge_pct", 0), reverse=True)

    embed = discord.Embed(
        title="\U0001F3BE Today's Tennis Board",
        description=f"{len(plays)} ATP/WTA play{'s' if len(plays) != 1 else ''} "
                    f"the model likes today. Edges shown are pre-match.",
        color=LL.RECAP, timestamp=now_utc(),
    )
    for p in plays[:12]:
        edge = p.get("edge_pct")
        prob = p.get("prob")
        mkt = p.get("market_odds")
        pct = round((prob or 0) * 100) if prob is not None else None
        val = []
        if pct is not None:
            val.append(f"Model {pct}%")
        if mkt is not None:
            val.append(f"mkt {'+' if mkt > 0 else ''}{mkt}")
        if isinstance(edge, (int, float)):
            val.append(f"**+{edge:.1f}%** edge")
        name = p.get("pick", "—")
        if p.get("match"):
            name += f" — {p['match']}"
        embed.add_field(name=name[:250], value=" · ".join(val) or "—", inline=False)
    if len(plays) > 12:
        embed.set_footer(text=f"+{len(plays) - 12} more on thelinelogic.com · ATP/WTA only")
    else:
        embed.set_footer(text="Challenger/ITF shown on site but not tracked · thelinelogic.com")
    return embed


@tasks.loop(time=dtime(hour=TENNIS_DIGEST_HOUR_UTC, minute=0, tzinfo=timezone.utc))
async def tennis_digest_loop():
    if not TENNIS_DIGEST_ENABLED:
        return
    # prefer a dedicated tennis channel, fall back to the daily-model channel
    cid = (CHANNEL_IDS.get("tennis_digest") or CHANNEL_IDS.get("daily_model"))
    channel = await _resolve_channel(cid)
    if channel is None:
        return
    embed = await build_tennis_digest()
    if embed is None:
        log.info("tennis digest: no qualifying ATP/WTA plays today")
        return
    try:
        role = role_mention("tennis")
        await channel.send(content=role or None, embed=embed)
        log.info("tennis digest posted")
    except Exception as e:
        log.warning("tennis digest post failed: %s", e)


# ---------------------------------------------------------------------------
# Live graded-results feed
# ---------------------------------------------------------------------------
# Posts every pick as it settles — WINS AND LOSSES ALIKE. A wins-only "hit
# feed" is what the fake-capper accounts run, and copying it would quietly
# contradict the one claim this whole product rests on ("nothing deleted").
# The reds are the point: a live, unedited stream of graded results is proof
# that can't be faked, and it costs nothing to show because the record is
# already public.
GRADED_FEED_ENABLED = os.environ.get("GRADED_FEED_ENABLED", "1") == "1"
GRADED_FEED_INTERVAL_MIN = int(os.environ.get("GRADED_FEED_INTERVAL_MIN", "15"))
_graded_seen: set[str] = set()
_graded_seeded = False


def _graded_key(day_date, p) -> str:
    """Stable id for a settled play so it's posted exactly once. The feed's own
    key (date|sport|game|market) when it sends one."""
    return p.get("key") or f"{day_date}|{(p.get('sport') or '').lower()}|{p.get('pick') or ''}"


async def _fetch_graded(days: int = 1):
    """Settled picks from /api/results/recent. Shape (confirmed against the
    site's own Recent Results view):
        {summary:{record}, days:[{date, record, picks:[{won,pick,prob,sport}]}]}
    """
    try:
        async with aiohttp.ClientSession() as session:
            return await fetch_json(session, "/api/results/recent",
                                    params={"days": days}, timeout=25)
    except Exception:
        log.exception("graded feed fetch failed")
        return None


@tasks.loop(minutes=GRADED_FEED_INTERVAL_MIN)
async def graded_results_feed():
    global _graded_seeded
    if not GRADED_FEED_ENABLED:
        return
    channel_id = CHANNEL_IDS.get("graded_results")
    if not channel_id:
        return
    data = await _fetch_graded(1)
    if not data:
        return
    days = data.get("days") or []

    # First pass after a (re)start: remember what's already settled but DON'T
    # post it. Without this, every redeploy would dump the whole day back into
    # the channel.
    if not _graded_seeded:
        for day in days:
            for p in (day.get("picks") or []):
                _graded_seen.add(_graded_key(day.get("date"), p))
        _graded_seeded = True
        log.info("graded feed seeded with %d already-settled picks", len(_graded_seen))
        return

    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except Exception as e:
            log.warning("graded feed: can't load channel %s: %s", channel_id, e)
            return

    posted = 0
    for day in days:
        for p in (day.get("picks") or []):
            key = _graded_key(day.get("date"), p)
            if key in _graded_seen:
                continue
            _graded_seen.add(key)
            res = p.get("result") or ("win" if p.get("won") else "loss")
            sport = (p.get("sport") or "").upper()
            prob = p.get("prob")
            head = {"win": "\u2705 Win", "loss": "\u274C Loss", "push": "\u2796 Push"}.get(res, "\u274C Loss")
            price = _fmt_odds(p.get("odds"))
            e = discord.Embed(
                title=f"{head} \u2014 {p.get('pick','')}" + (f" ({price})" if price else ""),
                color=LL.for_result(res),
                timestamp=now_utc(),
            )
            bits = []
            if sport:
                bits.append(sport)
            st = p.get("stake")
            if isinstance(st, (int, float)):
                bits.append(f"{st:g}u")
            if isinstance(p.get("units"), (int, float)):
                bits.append(f"{p['units']:+.2f}u")
            if prob is not None:
                bits.append(f"model had it {prob}%")
            if bits:
                e.description = " \u00b7 ".join(bits)
            e.set_footer(text="Graded at the posted line and price \u2014 wins and losses both posted \u2022 thelinelogic.com")
            try:
                await channel.send(embed=e)
                posted += 1
            except Exception as ex:
                log.warning("graded feed post failed: %s", ex)
            # a busy slate shouldn't machine-gun the channel
            if posted >= 12:
                return
    if posted:
        log.info("graded feed posted %d newly settled pick(s)", posted)


async def post_results_recap() -> tuple[bool, str]:
    channel_id = CHANNEL_IDS.get("official_results")
    if not channel_id:
        return False, "CHANNEL_OFFICIAL_RESULTS isn't set."
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except Exception as e:
            return False, f"Couldn't load channel `{channel_id}`: {e}"
    embed = await build_results_embed(1)
    if embed is None:
        return False, "Couldn't reach the results endpoint."
    try:
        await channel.send(embed=embed)
    except discord.Forbidden:
        return False, f"Can't post in <#{channel_id}> — needs Send Messages + Embed Links."
    return True, "posted"


@tasks.loop(time=dtime(hour=RESULTS_POST_HOUR_UTC, minute=0, tzinfo=timezone.utc))
async def results_post_loop():
    if not RESULTS_POST_ENABLED:
        return
    try:
        ok, reason = await post_results_recap()
        if not ok:
            log.warning("results recap skipped: %s", reason)
    except Exception:
        log.exception("results recap loop failed")


@results_post_loop.before_loop
async def _before_results_post():
    await bot.wait_until_ready()


# ---------- Whale + Edge alerts ----------
# Two tiers, two channels:
#   Whale (>= WHALE_MIN edge)  -> #whale-alerts, 🐋 role
#   Edge  (EDGE_MIN..WHALE_MIN) -> #edge-alerts, sport role
# Dedupes per day so nothing double-posts, and a play only fires in ONE tier.

# Raw model-edge scanner (every pick with a 4%+ edge, official play or not). Off by
# default since the official plays feed below replaces it: the site's plays use
# stricter rules (price -250..+250, 2-15 pt edge, spreads in football/basketball,
# huge "edges" treated as stale lines), and two alert streams that disagree hurt
# trust. Set EDGE_ALERTS_ENABLED=1 to bring the raw scanner back.
EDGE_ALERTS_ENABLED = os.environ.get("EDGE_ALERTS_ENABLED", "0") == "1"
WHALE_MIN = float(os.environ.get("WHALE_MIN", "12"))    # >= this = whale
EDGE_MIN = float(os.environ.get("EDGE_MIN", "4"))       # this..WHALE_MIN = regular edge
EDGE_ALERT_INTERVAL_MIN = int(os.environ.get("EDGE_ALERT_INTERVAL_MIN", "90"))
EDGE_CHANNEL_ID = int(os.environ.get("CHANNEL_EDGE_ALERTS", "0"))
# Low-tier tennis (ITF futures, Challengers) has thin, stale lines — big "edges"
# there are usually data noise rather than real value. Excluded from both tiers.
EDGE_EXCLUDE_TIERS = {
    t.strip().upper()
    for t in os.environ.get("EDGE_EXCLUDE_TIERS", "ITF,CHALLENGER").split(",")
    if t.strip()
}
_edge_seen: dict[str, set] = {}


def _edge_key(p) -> str:
    return f"{p.get('sport')}|{p.get('match')}|{p.get('pick')}"


def _already_started(p) -> bool:
    """True if the match has begun (or begins within a 2-min grace window).

    Alerting on a game that's already underway is worse than not alerting: the
    line has moved, the model's pre-game number is stale, and it reads as the
    bot spamming dead events. The board occasionally keeps a just-started game
    listed, so this is the gate that keeps those out of the alert channels."""
    ts = p.get("start_ts")
    if not ts:
        return False                     # unknown start -> don't block (fail open)
    try:
        if isinstance(ts, (int, float)):
            start = datetime.fromtimestamp(float(ts), tz=timezone.utc)
        else:
            s = str(ts).replace("Z", "+00:00")
            start = datetime.fromisoformat(s)
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
    except Exception:
        return False
    return datetime.now(timezone.utc) >= start + timedelta(minutes=2)


async def _resolve_channel(cid):
    if not cid:
        return None
    ch = bot.get_channel(cid)
    if ch is None:
        try:
            ch = await bot.fetch_channel(cid)
        except Exception:
            return None
    return ch


async def scan_edge_alerts() -> int:
    """Scan the board; post NEW qualifying plays to the whale or edge channel."""
    whale_ch = await _resolve_channel(EDGE_ALERTS_CHANNEL_ID)   # CHANNEL_WHALE_ALERTS
    edge_ch = await _resolve_channel(EDGE_CHANNEL_ID)           # CHANNEL_EDGE_ALERTS
    if whale_ch is None and edge_ch is None:
        return 0

    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/picks/quick", timeout=25)
        except Exception:
            log.warning("alert scan: board fetch failed")
            return 0

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    seen = _edge_seen.setdefault(today, set())
    for k in list(_edge_seen.keys()):
        if k != today:
            _edge_seen.pop(k, None)

    posted = 0
    skipped_tier = 0
    for p in (data.get("picks") or []):
        edge = p.get("edge_pct")
        if not isinstance(edge, (int, float)) or edge < EDGE_MIN:
            continue
        if p.get("market_odds") is None:
            continue
        tier = str(p.get("tier") or "").strip().upper()
        if tier and tier in EDGE_EXCLUDE_TIERS:
            skipped_tier += 1
            continue
        # never alert on a match that's already underway — the pre-game edge is
        # stale the moment the first point is played
        if _already_started(p):
            continue
        key = _edge_key(p)
        if key in seen:
            continue

        is_whale = edge >= WHALE_MIN
        target = whale_ch if is_whale else edge_ch
        if target is None:
            # tier has no channel configured — skip rather than misroute
            continue

        prob_pct = round((p.get("prob") or 0) * 100)
        if is_whale:
            embed = discord.Embed(
                title=f"🐋 Whale Alert — {p.get('pick','—')}",
                description=f"**{p.get('match', '')}**\nA rare **+{edge:.1f}%** edge just crossed the board.",
                color=LL.RECAP, timestamp=now_utc(),
            )
            footer = "Big edges carry big variance — still not a guarantee • thelinelogic.com"
            mention = role_mention("whale") or role_mention(str(p.get("sport", "")).lower())
        else:
            embed = discord.Embed(
                title=f"📈 Edge Play — {p.get('pick','—')}",
                description=f"**{p.get('match', '')}**\nThe model has a **+{edge:.1f}%** edge here.",
                color=LL.LIVE, timestamp=now_utc(),
            )
            footer = "Value play, not a guarantee • thelinelogic.com"
            mention = role_mention(str(p.get("sport", "")).lower())

        embed.add_field(name="Sport", value=str(p.get("sport", "")).upper(), inline=True)
        embed.add_field(name="Model", value=f"{prob_pct}%", inline=True)
        embed.add_field(name="Market line", value=_fmt_odds(p.get("market_odds")), inline=True)
        embed.add_field(name="Model fair line", value=_fmt_odds(p.get("fair_odds")), inline=True)
        embed.add_field(name="Edge", value=f"**+{edge:.1f}%**", inline=True)
        if p.get("event_time"):
            embed.add_field(name="Start", value=str(p["event_time"]), inline=True)
        embed.set_footer(text=footer)

        try:
            await target.send(content=mention or None, embed=embed)
            seen.add(key)
            posted += 1
            await asyncio.sleep(1)
        except Exception:
            log.warning("alert send failed", exc_info=True)

    if posted or skipped_tier:
        note = f"Posted {posted} alert(s)."
        if skipped_tier:
            note += f" Skipped {skipped_tier} low-tier tennis play(s)."
        await bot_log(note)
    return posted


@tasks.loop(minutes=EDGE_ALERT_INTERVAL_MIN)
async def edge_alert_loop():
    if not EDGE_ALERTS_ENABLED:
        return
    try:
        await scan_edge_alerts()
    except Exception:
        log.exception("edge alert loop failed")


@edge_alert_loop.before_loop
async def _before_edge_alerts():
    await bot.wait_until_ready()


# ---------- Slash commands ----------

# ---------- Official plays feed (the plays the website posts and locks) ----------
# The ONE alert stream: every play Line Logic posts on Today's Plays lands here
# once, with its stake, edge, the model's line and the "playable to" number (the
# worst line/price that still has the minimum edge). Each alert carries a
# "Track it" button that copies the play into the member's /mystats record at
# the posted number, and an "Open on Line Logic" link. The message then keeps
# itself current: if the market moves past the playable-to number it says so,
# and when the game is graded it turns into the receipt (WON/LOST, units).
# While this feed runs, the backend's plain webhook alert stands down (the bot
# polls /api/plays with an X-LL-Bot header, which the backend sees), so plays
# never double-post. Top plays (TOP_PLAY_UNITS+) go to the whale channel.

PLAYS_FEED_ENABLED = os.environ.get("PLAYS_FEED_ENABLED", "1") == "1"
PLAYS_FEED_INTERVAL_MIN = int(os.environ.get("PLAYS_FEED_INTERVAL_MIN", "3"))
PLAYS_CHANNEL_ID = int(os.environ.get("CHANNEL_PLAYS") or os.environ.get("CHANNEL_EDGE_ALERTS")
                       or os.environ.get("CHANNEL_DAILY_MODEL") or "0")
TOP_PLAY_UNITS = float(os.environ.get("TOP_PLAY_UNITS", "2"))
# Line Logic Pro. With the site's paywall on, only the day's free play goes to
# the public plays channel in full. Every other play goes to CHANNEL_PRO_PLAYS
# (a channel only your Pro role can see); the public channel gets a locked
# teaser that turns into the full receipt once the game is graded.
# LL_PLAYS_KEY must match PLAYS_BOT_KEY on the website, or the feed only sees
# the free play.
PRO_PLAYS_CHANNEL_ID = int(os.environ.get("CHANNEL_PRO_PLAYS", "0"))
LL_PLAYS_KEY = os.environ.get("LL_PLAYS_KEY", "").strip()
PRO_URL = os.environ.get("PRO_URL", "https://www.thelinelogic.com/#pro")
SITE_URL = os.environ.get("SITE_URL", "https://www.thelinelogic.com").rstrip("/")
_PLAYS_STATE_PATH = os.environ.get("PLAYS_STATE_PATH", "plays_state.json")
_plays_state = {"seen": [], "msgs": {}}
_plays_booted = False


def _plays_state_load():
    global _plays_booted
    try:
        with open(_PLAYS_STATE_PATH) as f:
            d = _json.load(f)
        _plays_state["seen"] = list(d.get("seen") or [])[-2000:]
        _plays_state["msgs"] = dict(d.get("msgs") or {})
        _plays_booted = True          # we have history: alert anything new right away
    except Exception:
        pass


def _plays_state_save():
    try:
        msgs = dict(list(_plays_state["msgs"].items())[-400:])
        with open(_PLAYS_STATE_PATH + ".tmp", "w") as f:
            _json.dump({"seen": _plays_state["seen"][-2000:], "msgs": msgs}, f)
        os.replace(_PLAYS_STATE_PATH + ".tmp", _PLAYS_STATE_PATH)
    except Exception:
        log.warning("plays state save failed", exc_info=True)


def _ct_today():
    return (datetime.now(timezone.utc) - timedelta(hours=6)).date()


def _play_key(p) -> str:
    return f"{p.get('sport')}|{p.get('ref')}|{p.get('kind')}"


def _fmt_line(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return "—"
    if abs(x) < 0.01:
        return "PK"
    return f"+{x:g}" if x > 0 else f"{x:g}"


def _fmt_price(v):
    try:
        v = int(round(float(v)))
    except (TypeError, ValueError):
        return "—"
    if abs(v) == 100:
        return "EVEN"
    return f"+{v}" if v > 0 else str(v)


def _playable_txt(p):
    if p.get("kind") == "spread" and p.get("buy_line") is not None:
        return f"{_fmt_line(p['buy_line'])} (-110)"
    if p.get("buy_price") is not None:
        return _fmt_price(p["buy_price"])
    return None


def _play_state(p) -> str:
    """'win' | 'loss' | 'push' | 'moved' | 'live'."""
    if p.get("result") in ("win", "loss", "push"):
        return p["result"]
    now = p.get("close_num")
    if now is None:
        return "live"
    if p.get("kind") == "spread" and p.get("buy_line") is not None:
        return "moved" if float(now) < float(p["buy_line"]) - 1e-9 else "live"
    if p.get("kind") != "spread" and p.get("buy_price") is not None:
        return "moved" if float(now) < float(p["buy_price"]) else "live"
    return "live"


def _play_embed(p, state: str) -> discord.Embed:
    pick = p.get("pick") or "—"
    price = _fmt_price(p.get("price"))
    stake = p.get("stake_u")
    kind = p.get("kind")
    if state in ("win", "loss", "push"):
        u = p.get("units") or 0
        head = {"win": f"✅ WON {u:+.2f}u", "loss": f"❌ LOST {u:+.2f}u", "push": "➖ PUSH"}[state]
        title = f"{head} — {pick} {price}"
        color = LL.for_result(state)
    else:
        top = isinstance(stake, (int, float)) and stake >= TOP_PLAY_UNITS
        title = f"{'🐋 Top play' if top else '🎯 Official play'} — {pick} {price}"
        color = LL.NOEDGE if state == "moved" else (LL.RECAP if top else LL.LIVE)
    desc = f"**{p.get('match', '')}**"
    if p.get("event_time"):
        desc += f" · {p['event_time']}"
    embed = discord.Embed(title=title[:256], description=desc, color=color, timestamp=now_utc())
    embed.add_field(name="Sport", value=str(p.get("sport", "")).upper(), inline=True)
    if isinstance(stake, (int, float)):
        embed.add_field(name="Stake", value=f"{stake:g}u" + (" (half)" if p.get("caution") else ""), inline=True)
    if isinstance(p.get("edge_pct"), (int, float)):
        embed.add_field(name="Edge", value=f"**+{p['edge_pct']:.1f}%**", inline=True)
    if isinstance(p.get("prob"), (int, float)):
        lab = ("to cover" if kind == "spread" else "draw" if kind == "draw"
               else "to hit" if kind == "prop" else "to win")
        embed.add_field(name="Model", value=f"{round(p['prob'] * 100)}% {lab}", inline=True)
    if kind == "spread" and p.get("model_line") is not None:
        embed.add_field(name="Model line", value=_fmt_line(p["model_line"]), inline=True)
    if kind == "prop" and p.get("model_line") is not None:
        embed.add_field(name="Projection", value=f"{p['model_line']:g}", inline=True)
    pt = _playable_txt(p)
    if pt and state not in ("win", "loss", "push"):
        embed.add_field(name="Playable to", value=f"**{pt}**", inline=True)
    if p.get("caution") and state not in ("win", "loss", "push"):
        embed.add_field(name="⚠️ Half stake",
                        value=f"{str(p['caution'])[:900]}. The edge is still there, so it posts, sized down.",
                        inline=False)
    if state == "moved":
        now = p.get("close_num")
        now_txt = _fmt_line(now) if kind == "spread" else _fmt_price(now)
        embed.add_field(name="⚠️ Line moved",
                        value=(f"Now **{now_txt}**, past the playable-to number: not a play at this price. "
                               f"If you already have it, you hold a better number than the market."),
                        inline=False)
    if state in ("win", "loss", "push") and p.get("close"):
        bc = p.get("beat_close")
        clv = " ✓ beat the close" if bc is True else (" · closed better" if bc is False else "")
        embed.add_field(name="Close", value=f"{p['close']}{clv}", inline=True)
    embed.set_footer(text="Locked when posted • graded at this price • thelinelogic.com")
    return embed


class TrackPlayButton(discord.ui.DynamicItem[discord.ui.Button],
                      template=r"llplay:(?P<sport>[a-z]+):(?P<ref>[A-Za-z0-9_\-]+):(?P<kind>[a-z]+)"):
    """'Track it' on a play alert: copies the official play into the member's
    capper record at the posted number. Survives bot restarts (dynamic item)."""

    def __init__(self, sport: str, ref: str, kind: str):
        super().__init__(discord.ui.Button(label="Track it", emoji="✅", style=discord.ButtonStyle.success,
                                           custom_id=f"llplay:{sport}:{ref}:{kind}"[:100]))
        self.sport, self.ref, self.kind = sport, ref, kind

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["sport"], match["ref"], match["kind"])

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        body = {"user_id": str(interaction.user.id), "username": interaction.user.display_name,
                "sport": self.sport, "ref": self.ref, "kind": self.kind}
        try:
            async with aiohttp.ClientSession() as session:
                data = await post_json(session, "/api/capper/track-play", body, timeout=15)
        except Exception:
            log.warning("track-play failed", exc_info=True)
            await interaction.followup.send("Couldn't reach Line Logic — try again in a moment.", ephemeral=True)
            return
        if not data.get("ok"):
            await interaction.followup.send(data.get("message") or "Couldn't track that one.", ephemeral=True)
            return
        price = _fmt_price(data.get("market_odds"))
        if data.get("duplicate"):
            msg = f"Already in your record: **{data.get('pick')}** {price}."
        else:
            msg = (f"Tracked: **{data.get('pick')}** {price} · {data.get('stake_units'):g}u, at the posted number. "
                   f"It grades itself when the game ends. `/mystats` for your record.")
        await interaction.followup.send(msg, ephemeral=True)


def _play_view(p, graded: bool) -> discord.ui.View:
    v = discord.ui.View(timeout=None)
    if not graded and p.get("kind") in ("spread", "moneyline"):
        v.add_item(TrackPlayButton(str(p.get("sport")), str(p.get("ref")), str(p.get("kind"))))
    v.add_item(discord.ui.Button(label="Open on Line Logic", url=f"{SITE_URL}/#plays"))
    return v


async def _fetch_plays(session, day) -> dict:
    url = f"{LINE_LOGIC_API_BASE}/api/plays"
    headers = {"X-LL-Bot": "plays"}
    if LINE_LOGIC_API_KEY:
        headers["Authorization"] = f"Bearer {LINE_LOGIC_API_KEY}"
    if LL_PLAYS_KEY:
        headers["X-LL-Key"] = LL_PLAYS_KEY
    async with session.get(url, params={"date": day.isoformat()}, headers=headers,
                           timeout=aiohttp.ClientTimeout(total=25)) as resp:
        resp.raise_for_status()
        return await resp.json()


async def scan_plays() -> int:
    """Post new official plays; keep earlier alerts current (line moved / graded)."""
    global _plays_booted
    today = _ct_today()
    plays = []
    async with aiohttp.ClientSession() as session:
        for d in (today - timedelta(days=1), today):
            try:
                data = await _fetch_plays(session, d)
                for p in data.get("plays") or []:
                    p["_paywall"] = bool(data.get("paywall"))
                    plays.append(p)
            except Exception:
                log.warning("plays feed: fetch %s failed", d)
    seen = set(_plays_state["seen"])
    posted = 0
    if not _plays_booted:
        # first run with no saved state (fresh deploy): don't re-announce plays
        # that already went out; just start watching from here
        for p in plays:
            seen.add(_play_key(p))
        _plays_state["seen"] = list(seen)
        _plays_booted = True
        _plays_state_save()
        return 0
    main_ch = await _resolve_channel(PLAYS_CHANNEL_ID)
    whale_ch = await _resolve_channel(EDGE_ALERTS_CHANNEL_ID)
    pro_ch = await _resolve_channel(PRO_PLAYS_CHANNEL_ID) if PRO_PLAYS_CHANNEL_ID else None
    for p in sorted(plays, key=lambda x: -(x.get("edge_pct") or 0)):
        key = _play_key(p)
        state = _play_state(p)
        gated = bool(p.get("_paywall") and not p.get("free_play")) or bool(p.get("locked"))
        if key not in seen:
            seen.add(key)
            if p.get("result"):
                continue                      # graded before we ever saw it
            if gated:
                posted += await _post_gated(p, key, state, main_ch, pro_ch)
                continue
            stake = p.get("stake_u")
            top = isinstance(stake, (int, float)) and stake >= TOP_PLAY_UNITS
            ch = (whale_ch if (top and whale_ch) else main_ch)
            if ch is None:
                continue
            mention = role_mention(str(p.get("sport", "")).lower())
            if top and role_mention("whale"):
                mention = " ".join(m for m in (role_mention("whale"), mention) if m)
            try:
                msg = await ch.send(content=mention or None, embed=_play_embed(p, state),
                                    view=_play_view(p, graded=False))
                _plays_state["msgs"][key] = {"ch": ch.id, "msg": msg.id, "state": state}
                posted += 1
                await asyncio.sleep(1)
            except Exception:
                log.warning("play alert send failed", exc_info=True)
            continue
        await _unlock_teaser(p, key, state)
        ref = _plays_state["msgs"].get(key)
        if p.get("locked"):
            continue                          # no key: nothing to show until it's graded
        if not ref or ref.get("state") == state or ref.get("state") in ("win", "loss", "push"):
            continue
        try:
            ch = await _resolve_channel(ref["ch"])
            msg = await ch.fetch_message(ref["msg"])
            graded = state in ("win", "loss", "push")
            await msg.edit(embed=_play_embed(p, state), view=_play_view(p, graded=graded))
            ref["state"] = state
            await asyncio.sleep(1)
        except Exception:
            log.warning("play alert edit failed", exc_info=True)
            ref["state"] = state               # don't retry a deleted message forever
    _plays_state["seen"] = list(seen)
    _plays_state_save()
    if posted:
        await bot_log(f"Posted {posted} new official play(s).")
    return posted


def _play_teaser_embed(p) -> discord.Embed:
    sport = str(p.get("sport", "")).upper()
    kind = {"spread": "Spread", "moneyline": "Moneyline", "draw": "Draw",
            "prop": "Player prop"}.get(p.get("kind"), "Play")
    stake = p.get("stake_u")
    e = discord.Embed(
        title=f"🔒 New Line Logic Pro play · {sport}",
        description=(f"{kind}{f' · {stake:g}u' if isinstance(stake, (int, float)) else ''}\n"
                     "Pro members have it now with the price and the number it's playable to. "
                     "It unlocks right here when the game ends, win or lose."),
        color=BRAND_COLOR, timestamp=now_utc())
    e.set_footer(text="One play a day is free for everyone • thelinelogic.com")
    return e


def _pro_view() -> discord.ui.View:
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Button(label="Get Line Logic Pro", url=PRO_URL))
    return v


async def _post_gated(p, key, state, main_ch, pro_ch) -> int:
    """A Pro play: in full to the Pro channel, a locked teaser to the public one."""
    n = 0
    if pro_ch is not None and not p.get("locked"):
        try:
            msg = await pro_ch.send(content=role_mention(str(p.get("sport", "")).lower()) or None,
                                    embed=_play_embed(p, state), view=_play_view(p, graded=False))
            _plays_state["msgs"][key] = {"ch": pro_ch.id, "msg": msg.id, "state": state}
            n += 1
            await asyncio.sleep(1)
        except Exception:
            log.warning("pro play send failed", exc_info=True)
    if main_ch is not None:
        try:
            msg = await main_ch.send(embed=_play_teaser_embed(p), view=_pro_view())
            _plays_state["msgs"][key + "|pub"] = {"ch": main_ch.id, "msg": msg.id, "state": "locked"}
            await asyncio.sleep(1)
        except Exception:
            log.warning("pro teaser send failed", exc_info=True)
    return n


async def _unlock_teaser(p, key, state):
    """Once a Pro play is graded, its public teaser becomes the full receipt."""
    ref = _plays_state["msgs"].get(key + "|pub")
    if not ref or ref.get("state") in ("win", "loss", "push") or state not in ("win", "loss", "push"):
        return
    if p.get("locked") or not p.get("pick"):
        return
    try:
        ch = await _resolve_channel(ref["ch"])
        msg = await ch.fetch_message(ref["msg"])
        e = _play_embed(p, state)
        e.title = ("🔓 Unlocked · " + (e.title or ""))[:256]
        await msg.edit(embed=e, view=_play_view(p, graded=True))
        await asyncio.sleep(1)
    except Exception:
        log.warning("teaser unlock failed", exc_info=True)
    ref["state"] = state


@tasks.loop(minutes=PLAYS_FEED_INTERVAL_MIN)
async def plays_feed_loop():
    try:
        await scan_plays()
    except Exception:
        log.exception("plays feed failed")


@plays_feed_loop.before_loop
async def _before_plays_feed():
    await bot.wait_until_ready()


@bot.tree.command(name="ev", description="Expected value calculator — compare your sportsbook's odds to a win probability")
@app_commands.checks.cooldown(6, 60.0, key=lambda i: i.user.id)  # board scan
@app_commands.describe(
    odds="The American odds at your book (e.g. -110, +145)",
    win_prob="True win probability as a percent (e.g. 55) or decimal (0.55)",
    stake="Optional stake in units (default 1)",
)
async def ev_command(interaction: discord.Interaction, odds: int,
                     win_prob: float, stake: float = 1.0):
    # accept 55 or 0.55
    p = win_prob / 100.0 if win_prob > 1 else win_prob
    if not (0 < p < 1):
        await interaction.response.send_message(
            "Win probability should be between 0 and 100 (e.g. `55`) or 0 and 1 (e.g. `0.55`).",
            ephemeral=True)
        return
    if odds == 0 or -100 < odds < 100:
        await interaction.response.send_message(
            "American odds must be ≥ +100 or ≤ -100 (e.g. `+145` or `-110`).",
            ephemeral=True)
        return

    stake = max(0.1, min(stake, 1000.0))
    # profit on a win, per unit staked
    win_profit = (odds / 100.0) if odds > 0 else (100.0 / abs(odds))
    # implied probability from the odds (with vig)
    implied = (100.0 / (odds + 100.0)) if odds > 0 else (abs(odds) / (abs(odds) + 100.0))
    # EV per unit
    ev_unit = p * win_profit - (1 - p) * 1.0
    ev_total = ev_unit * stake
    ev_pct = ev_unit * 100.0
    # break-even prob = implied prob; edge = your prob minus implied
    edge = (p - implied) * 100.0
    # fair (no-vig) American odds for your probability
    if p >= 0.5:
        fair = -round((p / (1 - p)) * 100)
    else:
        fair = round(((1 - p) / p) * 100)
    fair_str = f"+{fair}" if fair > 0 else str(fair)

    positive = ev_unit > 0
    embed = discord.Embed(
        title="🧮 Expected Value",
        description=("**+EV — worth it** ✅" if positive else "**−EV — the price is too short** ❌"),
        color=(LL.WIN if positive else LL.LOSS),
        timestamp=now_utc(),
    )
    embed.add_field(name="Your odds", value=_fmt_odds(odds), inline=True)
    embed.add_field(name="Your win %", value=f"{p*100:.1f}%", inline=True)
    embed.add_field(name="Stake", value=f"{stake:g}u", inline=True)
    embed.add_field(name="Implied % (book)", value=f"{implied*100:.1f}%", inline=True)
    embed.add_field(name="Fair odds", value=fair_str, inline=True)
    embed.add_field(name="Edge", value=f"{edge:+.1f}%", inline=True)
    embed.add_field(
        name="Expected Value",
        value=f"**{ev_total:+.2f}u** per {stake:g}u bet  ({ev_pct:+.1f}% of stake)",
        inline=False,
    )
    embed.add_field(
        name="What this means",
        value=(f"At {_fmt_odds(odds)} you break even at **{implied*100:.1f}%**. "
               f"You think it wins **{p*100:.1f}%**, so this bet is "
               + ("**+EV** — mathematically profitable long-term."
                  if positive else "**−EV** — you'd lose money on this repeatedly.")),
        inline=False,
    )
    embed.set_footer(text="EV is long-run math, not a guarantee on any single bet • Line Logic")
    await interaction.response.send_message(embed=embed, ephemeral=is_private("ev"))



def _fmt_odds(v):
    """American odds as a display string (+150 / -164 / —)."""
    if v is None:
        return "—"
    try:
        v = int(round(float(v)))
    except (TypeError, ValueError):
        return str(v)
    return f"+{v}" if v > 0 else str(v)


def _pick_embed(p: dict) -> discord.Embed:
    """Build an embed from a pick object as returned by /api/picks/best and
    /api/picks/free (keys: sport, match, pick, prob 0-1, confidence,
    market_odds, fair_odds, edge_pct)."""
    prob_pct = round((p.get("prob") or 0) * 100)
    edge = p.get("edge_pct")
    edge_str = f"+{edge:.1f}%" if isinstance(edge, (int, float)) else "—"
    # color by edge: a real edge glows cyan (live opportunity), a priced-but-no-
    # edge play is amber, anything unpriced stays brand blue.
    if isinstance(edge, (int, float)) and edge > 0:
        _c = LL.LIVE
    elif p.get("market_odds") is not None:
        _c = LL.NOEDGE
    else:
        _c = LL.INFO

    embed = discord.Embed(
        title=f"📊 {p.get('pick', 'Pick')}",
        description=p.get("match", ""),
        color=_c,
        timestamp=now_utc(),
    )
    embed.add_field(name="Sport", value=str(p.get("sport", "—")).upper(), inline=True)
    embed.add_field(name="Model Win %", value=f"{prob_pct}%", inline=True)
    embed.add_field(name="Confidence", value=str(p.get("confidence", "—")), inline=True)
    embed.add_field(name="Market", value=_fmt_odds(p.get("market_odds")), inline=True)
    embed.add_field(name="Fair Odds", value=_fmt_odds(p.get("fair_odds")), inline=True)
    embed.add_field(name="Edge", value=edge_str, inline=True)
    embed.set_footer(text="Line Logic Model • thelinelogic.com")
    return embed


@bot.tree.command(name="model", description="The Line Logic model's read on any team — edge or not")
@app_commands.checks.cooldown(6, 60.0, key=lambda i: i.user.id)  # odds lookup
@app_commands.describe(
    name="Team or player, e.g. Braves",
    sport="Optional: pick a sport to narrow the search",
)
@app_commands.choices(sport=SPORT_CHOICES)
async def model_command(interaction: discord.Interaction, name: str,
                        sport: app_commands.Choice[str] | None = None):
    await interaction.response.defer(ephemeral=is_private("model"))
    params = {"team": name}
    if sport:
        params["sport"] = sport.value
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/model", params=params)
        except Exception:
            log.exception("model lookup failed for %s", name)
            await _reply(interaction, "model", "Couldn't reach the model right now — try again shortly.")
            return

    if not data.get("found"):
        await _reply(interaction, "model", 
            f"No upcoming game found for **{name}** in the next few days. "
            f"Check the spelling, or see the full board at thelinelogic.com"
        )
        return

    edge = data.get("edge_pct")
    has_edge = data.get("has_edge")
    win_pct = data.get("win_pct", round((data.get("prob") or 0) * 100))

    if has_edge:
        color = LL.EDGE  # green — there's an edge
        headline = f"✅ Edge found: **+{edge:.1f}%**"
    elif edge is not None:
        color = LL.NOEDGE  # amber — priced, no edge
        headline = "⚖️ No edge — the market price is fair or against this side."
    else:
        color = LL.INFO  # no market line captured yet
        headline = "ℹ️ No market line captured yet, so edge can't be computed."

    embed = discord.Embed(
        title=f"📊 {data.get('pick', name)}",
        description=f"{data.get('match', '')}\n{headline}",
        color=color,
        timestamp=now_utc(),
    )
    embed.add_field(name="Sport", value=str(data.get("sport", "—")).upper(), inline=True)
    embed.add_field(name="Model Win %", value=f"{win_pct}%", inline=True)
    embed.add_field(name="Confidence", value=str(data.get("confidence", "—")), inline=True)
    embed.add_field(name="Market", value=_fmt_odds(data.get("market_odds")), inline=True)
    embed.add_field(name="Fair Odds", value=_fmt_odds(data.get("fair_odds")), inline=True)
    embed.add_field(
        name="Edge",
        value=(f"+{edge:.1f}%" if isinstance(edge, (int, float)) else "—"),
        inline=True,
    )
    if data.get("date"):
        embed.set_footer(text=f"Game {data['date']} • Line Logic Model • thelinelogic.com")
    else:
        embed.set_footer(text="Line Logic Model • thelinelogic.com")
    await _reply(interaction, "model", embed=embed)


@bot.tree.command(name="today", description="Today's slate — how many games/matches are on the board per sport")
@app_commands.checks.cooldown(6, 60.0, key=lambda i: i.user.id)  # board scan
async def today_command(interaction: discord.Interaction):
    await interaction.response.defer()
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/slate", timeout=25)
        except Exception:
            log.exception("today slate lookup failed")
            await interaction.followup.send("Couldn't reach the model right now — try again shortly.")
            return

    counts = data.get("counts", {}) or {}
    if not counts:
        await interaction.followup.send("Nothing on the board today yet.")
        return

    # Display names + the unit each sport is counted in, in a sensible order
    SPORT_DISPLAY = [
        ("mlb", "⚾ Baseball", "games"),
        ("nba", "🏀 Basketball", "games"),
        ("wnba", "👟 WNBA", "games"),
        ("nfl", "🏈 Football", "games"),
        ("ncaaf", "🏟️ College Football", "games"),
        ("ncaab", "🎓 College Basketball", "games"),
        ("nhl", "🏒 Hockey", "games"),
        ("soccer", "⚽ Soccer", "matches"),
        ("tennis", "🎾 Tennis", "matches"),
        ("ufc", "🥊 UFC", "fights"),
        ("golf", "⛳ Golf", "events"),
    ]

    lines = []
    listed = set()
    for key, label, unit in SPORT_DISPLAY:
        n = counts.get(key, 0)
        if n:
            lines.append(f"{label}: **{n}** {unit}")
            listed.add(key)
    # catch any sport not in the display list
    for key, n in counts.items():
        if key not in listed and n:
            lines.append(f"{key.upper()}: **{n}**")

    total = data.get("total", sum(counts.values()))

    embed = discord.Embed(
        title="📅 Today's Line Logic Slate",
        description="\n".join(lines),
        color=BRAND_COLOR,
        timestamp=now_utc(),
    )
    embed.add_field(name="Total on the board", value=f"**{total}**", inline=False)
    embed.add_field(
        name="Want the plays?",
        value="Use `/model [team]` for a specific read, or check the daily model feed for the top edges.",
        inline=False,
    )
    embed.set_footer(text="Line Logic • thelinelogic.com")
    await interaction.followup.send(embed=embed)


def _prop_stat(p: dict) -> str:
    return str(p.get("stat") or p.get("label") or "").strip()


def _prop_edge(p: dict):
    """Signed gap between the model's projection and the book line. Positive =
    model projects OVER the line, negative = UNDER. None if either is missing."""
    proj, line = p.get("projection"), p.get("line")
    try:
        return float(proj) - float(line)
    except (TypeError, ValueError):
        return None


async def _games_for_sport(session, sport: str, ids_only: bool = False):
    path = "/api/mlb/games" if sport == "mlb" else f"/api/{sport}/games"
    data = await fetch_json(session, path, timeout=25)
    games = data if isinstance(data, list) else (data.get("games") or [])
    return games


@bot.tree.command(name="prop", description="Today's biggest player-prop edges from the Line Logic model")
@app_commands.checks.cooldown(5, 60.0, key=lambda i: i.user.id)  # odds lookup
@app_commands.describe(
    sport="Pick a sport",
    player="Optional: filter to one player, e.g. Judge",
)
@app_commands.choices(sport=PROP_SPORT_CHOICES)
async def prop_command(interaction: discord.Interaction,
                       sport: app_commands.Choice[str],
                       player: str = ""):
    await interaction.response.defer(ephemeral=is_private("prop"))
    sport_val = sport.value
    needle = player.lower().strip()

    async with aiohttp.ClientSession() as session:
        try:
            games = await _games_for_sport(session, sport_val)
        except Exception:
            log.exception("prop: games fetch failed for %s", sport_val)
            await _reply(interaction, "prop", f"Couldn't load today's {sport_val.upper()} games.")
            return

        # Only pull props for games that haven't finished (live/upcoming), and
        # cap how many games we hit so one command doesn't hammer the backend.
        active = [g for g in games if str(g.get("status", "")).lower() not in
                  ("final", "finished", "post", "completed", "closed")]
        active = active[:8]
        if not active:
            await _reply(interaction, "prop", f"No upcoming {sport_val.upper()} games with props right now.")
            return

        collected = []
        for g in active:
            gid = g.get("id") or g.get("game_id")
            if gid is None:
                continue
            try:
                pdata = await fetch_json(session, f"/api/{sport_val}/props/{gid}")
            except Exception:
                continue
            matchup = ""
            try:
                matchup = f"{(g.get('away') or {}).get('name','')} @ {(g.get('home') or {}).get('name','')}".strip(" @")
            except Exception:
                pass
            for pr in (pdata.get("props") or []):
                if pr.get("projection") is None or pr.get("line") is None:
                    continue
                if needle and needle not in str(pr.get("player", "")).lower():
                    continue
                edge = _prop_edge(pr)
                if edge is None:
                    continue
                pr["_edge"] = edge
                pr["_matchup"] = matchup
                collected.append(pr)

    if not collected:
        msg = (f"No props with a model projection for **{player}** today."
               if needle else f"No {sport_val.upper()} props with a model edge on the board yet.")
        await _reply(interaction, "prop", msg)
        return

    # Rank by absolute projection-vs-line gap — the model's strongest leans
    collected.sort(key=lambda p: abs(p["_edge"]), reverse=True)
    top = collected[:6]

    title = (f"🎯 {sport_val.upper()} Prop Edges — {player}"
             if needle else f"🎯 Today's Top {sport_val.upper()} Prop Edges")
    embed = discord.Embed(title=title, color=BRAND_COLOR, timestamp=now_utc())
    for pr in top:
        edge = pr["_edge"]
        lean = "OVER" if edge > 0 else "UNDER"
        stat = _prop_stat(pr)
        proj = pr.get("projection")
        line = pr.get("line")
        try:
            proj_s = f"{float(proj):g}"
            line_s = f"{float(line):g}"
        except (TypeError, ValueError):
            proj_s, line_s = str(proj), str(line)
        embed.add_field(
            name=f"{pr.get('player','—')} — {stat}",
            value=(f"Model **{lean} {line_s}** {stat}\n"
                   f"Projection {proj_s} vs line {line_s} • gap {abs(edge):.1f}"
                   + (f"\n{pr['_matchup']}" if pr.get("_matchup") else "")),
            inline=False,
        )
    embed.set_footer(text="Model projections — not a guarantee. Line Logic • thelinelogic.com")
    await _reply(interaction, "prop", embed=embed)


# ---------- AI explain layer ----------
# These call ONE backend route, /api/explain, which is where the LLM lives. The
# bot never talks to an LLM directly. Your backend feeds the LLM only your own
# model + context data, so the AI explains the pick — it never invents it. All
# three stay hidden until AI_EXPLAIN_ENABLED=1 and the backend route exists.

async def _explain_disabled_notice(interaction: discord.Interaction):
    await _reply(interaction, "prop", 
        "The AI explain feature isn't switched on yet. (It goes live once the "
        "`/api/explain` route is deployed on the backend and `AI_EXPLAIN_ENABLED=1`.)"
    )


@bot.tree.command(name="explain", description="AI breakdown of why the model likes a play — built on Line Logic's own data")
@app_commands.checks.cooldown(3, 60.0, key=lambda i: i.user.id)  # AI call
@app_commands.describe(query="Team, player, or matchup, e.g. Braves ML")
async def explain_command(interaction: discord.Interaction, query: str):
    await interaction.response.defer(ephemeral=is_private("explain"))
    if not AI_EXPLAIN_ENABLED:
        await _explain_disabled_notice(interaction)
        return
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/generate", params={"q": query, "mode": "full"})
        except Exception:
            log.exception("explain failed for %s", query)
            await _reply(interaction, "explain", f"Couldn't generate a breakdown for **{query}** right now.")
            return

    if not data.get("found"):
        await _reply(interaction, "explain", 
            f"No model play found for **{query}**. Try a team that's on today's board."
        )
        return
    if not data.get("content"):
        await _reply(interaction, "explain", 
            f"Found the play on **{query}**, but the AI write-up isn't available right now. "
            "Try `/model` for the numbers in the meantime."
        )
        return

    edge = data.get("edge_pct")
    edge_str = f"+{edge:.1f}%" if isinstance(edge, (int, float)) else "—"
    embed = discord.Embed(
        title=f"🧠 {data.get('pick', query)}",
        description=str(data["content"])[:4000],  # embed description hard limit
        color=BRAND_COLOR,
        timestamp=now_utc(),
    )
    if data.get("match"):
        embed.insert_field_at(0, name="Matchup", value=data["match"], inline=False)
    embed.add_field(name="Model Win %", value=f"{data.get('win_pct', '—')}%", inline=True)
    embed.add_field(name="Market", value=_fmt_odds(data.get("market_odds")), inline=True)
    embed.add_field(name="Edge", value=edge_str, inline=True)
    embed.set_footer(text="AI explains the model's read — not a guarantee, and lines move. Line Logic")
    await _reply(interaction, "explain", embed=embed)


@bot.tree.command(name="why", description="Quick bulleted reasons behind a model play")
@app_commands.checks.cooldown(3, 60.0, key=lambda i: i.user.id)  # AI call
@app_commands.describe(query="Team or player, e.g. Braves")
async def why_command(interaction: discord.Interaction, query: str):
    await interaction.response.defer(ephemeral=is_private("why"))
    if not AI_EXPLAIN_ENABLED:
        await _explain_disabled_notice(interaction)
        return
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/generate", params={"q": query, "mode": "why"})
        except Exception:
            log.exception("why failed for %s", query)
            await _reply(interaction, "why", f"Couldn't pull the quick view for **{query}** right now.")
            return

    bullets = data.get("bullets") or []
    if not data.get("found") or not bullets:
        await _reply(interaction, "why", f"No model play found for **{query}**.")
        return

    edge = data.get("edge_pct")
    edge_str = f"+{edge:.1f}%" if isinstance(edge, (int, float)) else "—"
    body = "\n".join(f"• {b}" for b in bullets[:6])
    embed = discord.Embed(
        title=f"⚡ Why: {data.get('pick', query)}",
        description=f"**Model edge: {edge_str}**\n\n{body}",
        color=BRAND_COLOR,
        timestamp=now_utc(),
    )
    embed.set_footer(text="Run /explain for the full breakdown • Line Logic")
    await _reply(interaction, "why", embed=embed)


@bot.tree.command(name="sources", description="What data fed a model play — honest provenance, no filler")
@app_commands.checks.cooldown(6, 60.0, key=lambda i: i.user.id)  # board scan
@app_commands.describe(query="Team or player")
async def sources_command(interaction: discord.Interaction, query: str):
    await interaction.response.defer(ephemeral=is_private("sources"))
    if not AI_EXPLAIN_ENABLED:
        await _explain_disabled_notice(interaction)
        return
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/generate", params={"q": query, "mode": "sources"})
        except Exception:
            log.exception("sources failed for %s", query)
            await _reply(interaction, "sources", f"Couldn't pull the data trail for **{query}** right now.")
            return

    sources = data.get("sources") or {}
    if not data.get("found") or not sources:
        await _reply(interaction, "sources", f"No data trail available for **{query}**.")
        return

    embed = discord.Embed(
        title=f"🔍 Data behind: {data.get('pick', query)}",
        description="Only what actually fed this projection is listed here.",
        color=BRAND_COLOR,
        timestamp=now_utc(),
    )
    for label, src in list(sources.items())[:10]:
        embed.add_field(name=str(label), value=f"✓ {src}", inline=True)
    embed.set_footer(text="Line Logic • thelinelogic.com")
    await _reply(interaction, "sources", embed=embed)


@bot.tree.command(name="confidence", description="What the model's confidence grade means for a play — not certainty of outcome")
@app_commands.checks.cooldown(6, 60.0, key=lambda i: i.user.id)  # board scan
@app_commands.describe(query="Team or player, e.g. Braves")
async def confidence_command(interaction: discord.Interaction, query: str):
    await interaction.response.defer(ephemeral=is_private("confidence"))
    if not AI_EXPLAIN_ENABLED:
        await _explain_disabled_notice(interaction)
        return
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/generate", params={"q": query, "mode": "confidence"})
        except Exception:
            log.exception("confidence failed for %s", query)
            await _reply(interaction, "confidence", f"Couldn't pull confidence for **{query}** right now.")
            return

    if not data.get("found"):
        await _reply(interaction, "confidence", f"No model play found for **{query}**.")
        return
    if not data.get("content"):
        await _reply(interaction, "confidence", 
            f"Found the play on **{query}**, but the AI output isn't available right now.")
        return

    embed = discord.Embed(
        title=f"🎯 Confidence: {data.get('confidence', '—')} — {data.get('pick', query)}",
        description=str(data["content"])[:2000],
        color=BRAND_COLOR,
        timestamp=now_utc(),
    )
    embed.set_footer(text="Confidence = quality of the opportunity, not certainty. Line Logic")
    await _reply(interaction, "confidence", embed=embed)


@bot.tree.command(name="tweet", description="A ready-to-post X blurb for a model play (copy-paste)")
@app_commands.describe(query="Team or player, e.g. Braves ML")
async def tweet_command(interaction: discord.Interaction, query: str):
    await interaction.response.defer(ephemeral=is_private("tweet"))
    if not AI_EXPLAIN_ENABLED:
        await _explain_disabled_notice(interaction)
        return
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/generate", params={"q": query, "mode": "tweet"})
        except Exception:
            log.exception("tweet failed for %s", query)
            await _reply(interaction, "tweet", f"Couldn't draft a post for **{query}** right now.")
            return

    if not data.get("found"):
        await _reply(interaction, "tweet", f"No model play found for **{query}**.")
        return
    if not data.get("content"):
        await _reply(interaction, "tweet", 
            f"Found the play on **{query}**, but the AI output isn't available right now.")
        return

    # Send as plain text in a code-style block so it's easy to copy on mobile
    await _reply(interaction, "tweet", f"**Draft post — copy below:**\n>>> {data['content']}")


@bot.tree.command(name="writeup", description="Long-form model breakdown (Overview, Model, Matchup, Market, Risks)")
@app_commands.checks.cooldown(2, 60.0, key=lambda i: i.user.id)  # AI call
@app_commands.describe(query="Team or player, e.g. Braves")
async def writeup_command(interaction: discord.Interaction, query: str):
    await interaction.response.defer(ephemeral=is_private("writeup"))
    if not AI_EXPLAIN_ENABLED:
        await _explain_disabled_notice(interaction)
        return
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/generate", params={"q": query, "mode": "writeup"}, timeout=40)
        except Exception:
            log.exception("writeup failed for %s", query)
            await _reply(interaction, "writeup", f"Couldn't generate a write-up for **{query}** right now.")
            return

    if not data.get("found"):
        await _reply(interaction, "writeup", f"No model play found for **{query}**.")
        return
    if not data.get("content"):
        await _reply(interaction, "writeup", 
            f"Found the play on **{query}**, but the AI output isn't available right now.")
        return

    # Write-ups can exceed Discord's 2000-char message limit — chunk safely.
    text = str(data["content"]).strip()
    header = f"🧠 **{data.get('pick', query)}** — {data.get('match', '')}\n\n"
    text = header + text
    # split into <=1900 char chunks, skipping any empty ones
    chunks = [text[i:i + 1900] for i in range(0, len(text), 1900)]
    chunks = [c for c in chunks if c.strip()]
    if not chunks:
        await _reply(interaction, "writeup", f"No write-up available for **{query}** right now.")
        return
    await _reply(interaction, "writeup", chunks[0])
    for extra in chunks[1:]:
        await _reply(interaction, "writeup", extra)


@bot.tree.command(name="ask", description="Ask about a model play — grounded in Line Logic's data, not a general chatbot")
@app_commands.checks.cooldown(2, 60.0, key=lambda i: i.user.id)  # AI call
@app_commands.describe(query="Team or player the question is about", question="Your question")
async def ask_command(interaction: discord.Interaction, query: str, question: str):
    await interaction.response.defer(ephemeral=is_private("ask"))
    if not AI_EXPLAIN_ENABLED:
        await _explain_disabled_notice(interaction)
        return
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(
                session, "/api/generate",
                params={"q": query, "mode": "ask", "question": question},
            )
        except Exception:
            log.exception("ask failed for %s", query)
            await _reply(interaction, "ask", "Couldn't answer that right now — try again shortly.")
            return

    if not data.get("found"):
        await _reply(interaction, "ask", 
            f"No model play found for **{query}**, so there's nothing grounded to answer from."
        )
        return

    answer = data.get("answer")
    if not answer:
        await _reply(interaction, "ask", "The model doesn't include enough to answer that confidently.")
        return

    embed = discord.Embed(
        title=f"💬 {query}",
        description=f"**Q:** {question}\n\n{str(answer)[:3500]}",
        color=BRAND_COLOR,
        timestamp=now_utc(),
    )
    embed.set_footer(text="Grounded in Line Logic's model data • not betting advice")
    await _reply(interaction, "ask", embed=embed)


# Static betting glossary — no LLM, no backend call, so it works even with AI off
# and costs nothing. Add terms freely. Keys are matched case-insensitively.
GLOSSARY = {
    "edge": "The gap between the model's fair price and the sportsbook's price. A positive edge means the book is offering more than the true odds — that's the value the model targets.",
    "clv": "Closing Line Value — whether you bet at a better price than the line closed at. Consistently beating the closing line is the strongest sign a model has real, repeatable value.",
    "ev": "Expected Value — the average profit or loss a bet would return if you could make it many times. Positive EV (+EV) means it's mathematically worth making, even if it loses on any given night.",
    "expected value": "Expected Value — the average profit or loss a bet would return if you could make it many times. Positive EV (+EV) means it's mathematically worth making, even if it loses on any given night.",
    "vig": "Vig (or juice) — the sportsbook's built-in commission. It's why a coin-flip bet pays -110 on both sides instead of +100; the book keeps the difference.",
    "juice": "Juice (or vig) — the sportsbook's built-in commission. It's why a coin-flip bet pays -110 on both sides instead of +100; the book keeps the difference.",
    "implied probability": "The win probability baked into a set of odds. -150 implies about 60%. Comparing implied probability to the model's probability is how an edge is found.",
    "unit": "A standard bet size, usually 1% of your bankroll. Sizing in units instead of dollars keeps your risk consistent and protects you through losing streaks.",
    "steam": "Steam — a fast, coordinated line move across many sportsbooks at once, usually from sharp money hitting the same side hard.",
    "sharp money": "Money from professional, winning bettors. Books move lines quickly when they detect it because it signals where the true price is heading.",
    "fair odds": "The price that matches the model's true win probability, with no sportsbook vig added. The edge is the distance between fair odds and the market price.",
}


@bot.tree.command(name="help", description="What LineBot can do — every command, grouped")
async def help_command(interaction: discord.Interaction):
    """Discoverability. With ~29 slash commands, nobody finds the good ones by
    accident. Grouped by what the user is actually trying to DO, not by
    internal structure. Ephemeral so it never clutters the channel.
    Admin/staff commands are deliberately omitted."""
    e = discord.Embed(
        title="🤖 LineBot — what I can do",
        description="Model picks, live edges, and a public track record.\n"
                    "*Every pick graded, win or lose.*",
        color=LL.INFO, timestamp=now_utc(),
    )
    e.add_field(
        name="📊 Today's plays",
        value=("`/today` — top value plays on today's board\n"
               "`/model` — look up any matchup's model line\n"
               "`/ev` — biggest edges right now\n"
               "`/prop` — player prop projections"),
        inline=False)
    e.add_field(
        name="🧠 Why the model likes it",
        value=("`/explain` — plain-English breakdown of a pick\n"
               "`/why` — the key factors behind an edge\n"
               "`/sources` — the data feeding a prediction\n"
               "`/confidence` — how strong the read is"),
        inline=False)
    e.add_field(
        name="🧾 Track record",
        value=("`/record` — verified W-L, units and ROI\n"
               "✅ **Track it** on any official play alert — one tap, at the posted number\n"
               "`/track` — log a pick to your own slip\n"
               "`/mystats` — your personal capper record\n"
               "`/cappers` — the community leaderboard\n"
               "`/room` — how the whole server is doing"),
        inline=False)
    e.add_field(
        name="🪜 Extras",
        value=("`/ladder` — the running Ladder Challenge\n"
               "`/learn` — plain-English betting term definitions\n"
               "`/ask` — ask the model a question\n"
               "`/stock` — markets module"),
        inline=False)
    e.set_footer(text="Not betting advice • thelinelogic.com")
    await interaction.response.send_message(embed=e, ephemeral=True)


@bot.tree.command(name="learn", description="Plain-English definition of a betting term")
@app_commands.describe(term="e.g. edge, CLV, EV, vig, implied probability, unit")
async def learn_command(interaction: discord.Interaction, term: str):
    key = term.lower().strip()
    definition = GLOSSARY.get(key)
    if not definition:
        # light fuzzy match so "closing line value" finds "clv", etc.
        for k, v in GLOSSARY.items():
            if key in k or k in key:
                definition = v
                break
    if not definition:
        available = ", ".join(sorted({k for k in GLOSSARY if " " not in k}))
        await interaction.response.send_message(
            f"I don't have a definition for **{term}** yet. Try one of: {available}",
            ephemeral=True,
        )
        return
    embed = discord.Embed(
        title=f"📚 {term.strip().title()}",
        description=definition,
        color=BRAND_COLOR,
    )
    embed.set_footer(text="Line Logic • learn the why, not just the pick")
    await interaction.response.send_message(embed=embed, ephemeral=is_private("learn"))


@bot.tree.command(name="track", description="Track a pick to your capper record (model-board picks only)")
@app_commands.checks.cooldown(5, 60.0, key=lambda i: i.user.id)  # odds lookup
@app_commands.describe(
    pick="Team or player, e.g. Braves",
    units="How many units (default 1)",
    sport="Optional: narrow the sport",
)
@app_commands.choices(sport=SPORT_CHOICES)
async def track_command(interaction: discord.Interaction, pick: str,
                        units: float = 1.0,
                        sport: app_commands.Choice[str] | None = None):
    await interaction.response.defer()
    body = {
        "user_id": str(interaction.user.id),
        "username": interaction.user.display_name,
        "team": pick,
        "stake_units": units,
    }
    if sport:
        body["sport"] = sport.value

    async with aiohttp.ClientSession() as session:
        try:
            url = f"{LINE_LOGIC_API_BASE}/api/capper/track"
            headers = {"Authorization": f"Bearer {LINE_LOGIC_API_KEY}"} if LINE_LOGIC_API_KEY else {}
            async with session.post(url, json=body, headers=headers,
                                    timeout=aiohttp.ClientTimeout(total=25)) as resp:
                data = await resp.json()
        except Exception:
            log.exception("track failed for %s", pick)
            await interaction.followup.send("Couldn't track that right now — try again shortly.")
            return

    if not data.get("ok"):
        if data.get("error") == "not_on_board":
            await interaction.followup.send(
                f"**{pick}** isn't on the model board right now, so it can't be tracked yet. "
                f"You can only track picks the model has on the current slate."
            )
        else:
            await interaction.followup.send("Couldn't track that pick — check the name and try again.")
        return

    odds = data.get("market_odds")
    odds_str = _fmt_odds(odds)
    embed = discord.Embed(
        title="✅ Pick Tracked",
        description=f"**{data.get('pick')}**\n{data.get('match','')}",
        color=LL.WIN,
        timestamp=now_utc(),
    )
    embed.add_field(name="Sport", value=str(data.get("sport", "—")).upper(), inline=True)
    embed.add_field(name="Odds", value=odds_str, inline=True)
    embed.add_field(name="Stake", value=f"{data.get('stake_units', 1)}u", inline=True)
    embed.set_footer(text=f"Tracked by {interaction.user.display_name} • graded after the game")

    # Slips go to the community slips channel so they form a live feed there
    # instead of flooding whatever channel the command was run in.
    posted_to = None
    if SLIPS_CHANNEL_ID and interaction.channel_id != SLIPS_CHANNEL_ID:
        ch = bot.get_channel(SLIPS_CHANNEL_ID)
        if ch is None:
            try:
                ch = await bot.fetch_channel(SLIPS_CHANNEL_ID)
            except Exception:
                ch = None
        if ch is not None:
            try:
                await ch.send(embed=embed)
                posted_to = ch
            except Exception:
                log.warning("slip post to slips channel failed", exc_info=True)

    if posted_to is not None:
        await interaction.followup.send(
            f"✅ Tracked **{data.get('pick')}** at {odds_str} for {data.get('stake_units', 1)}u "
            f"— posted in {posted_to.mention}.",
            ephemeral=True,
        )
    else:
        await interaction.followup.send(embed=embed)


@bot.tree.command(name="mystats", description="Your capper record — tracked picks, W/L, units, ROI")
@app_commands.checks.cooldown(8, 60.0, key=lambda i: i.user.id)  # db read
async def mystats_command(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=is_private("mystats"))
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/capper/stats",
                                    params={"user_id": str(interaction.user.id)}, timeout=20)
        except Exception:
            log.exception("mystats failed")
            await _reply(interaction, "mystats", "Couldn't pull your stats right now — try again shortly.")
            return

    if not data.get("total"):
        await _reply(interaction, "mystats", 
            "You haven't tracked any picks yet. Use `/track [team]` to start your record."
        )
        return

    units = data.get("units_pl")
    roi = data.get("roi_pct")
    win_pct = data.get("win_pct")
    embed = discord.Embed(
        title=f"📊 {interaction.user.display_name}'s Capper Record",
        color=LL.for_units(units) if isinstance(units, (int, float)) else LL.INFO,
        timestamp=now_utc(),
    )
    embed.add_field(name="Record", value=data.get("record", "0-0"), inline=True)
    embed.add_field(name="Win %", value=f"{win_pct}%" if win_pct is not None else "—", inline=True)
    embed.add_field(name="Pending", value=str(data.get("pending", 0)), inline=True)
    embed.add_field(name="Units", value=f"{units:+.2f}u" if isinstance(units, (int, float)) else "—", inline=True)
    embed.add_field(name="ROI", value=f"{roi:+.1f}%" if isinstance(roi, (int, float)) else "—", inline=True)
    embed.add_field(name="Total Tracked", value=str(data.get("total", 0)), inline=True)

    form = data.get("recent_form") or []
    if form:
        embed.add_field(
            name="Recent Form",
            value=" ".join("🟢" if x == "W" else "🔴" for x in form),
            inline=False,
        )

    by_sport = data.get("by_sport") or {}
    ranked = sorted(by_sport.items(), key=lambda kv: (kv[1].get("units_pl") or 0), reverse=True)
    lines = []
    for sp, s in ranked[:6]:
        emoji, label, _ = SPORT_LABEL_MAP.get(sp, ("", sp.upper(), ""))
        u = s.get("units_pl")
        rec = s.get("record", "0-0")
        pend = s.get("pending", 0)
        if (s.get("wins", 0) + s.get("losses", 0)) > 0:
            lines.append(f"{emoji} **{label}** — {rec} · {u:+.2f}u")
        elif pend:
            lines.append(f"{emoji} **{label}** — {pend} pending")
    if lines:
        embed.add_field(name="By Sport", value="\n".join(lines), inline=False)
    embed.set_footer(text="Line Logic • track picks with /track")
    await _reply(interaction, "mystats", embed=embed)


@bot.tree.command(name="cappers", description="The capper leaderboard — top tracked records in the server")
@app_commands.checks.cooldown(8, 60.0, key=lambda i: i.user.id)  # db read
@app_commands.describe(sort="Rank by units won (default) or win %")
@app_commands.choices(sort=[
    app_commands.Choice(name="Units", value="units"),
    app_commands.Choice(name="Win %", value="winpct"),
])
async def cappers_command(interaction: discord.Interaction,
                          sort: app_commands.Choice[str] | None = None):
    await interaction.response.defer()
    sort_val = sort.value if sort else "units"
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/capper/leaderboard",
                                    params={"sort": sort_val}, timeout=20)
        except Exception:
            log.exception("cappers failed")
            await interaction.followup.send("Couldn't load the leaderboard right now — try again shortly.")
            return

    cappers = data.get("cappers", [])
    if not cappers:
        building = data.get("building", 0)
        msg = "No ranked cappers yet — records show up here once picks are graded."
        if building:
            msg += f" ({building} capper{'s' if building != 1 else ''} building a record.)"
        await interaction.followup.send(msg)
        return

    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, c in enumerate(cappers):
        rank = medals[i] if i < 3 else f"**{i+1}.**"
        units = c.get("units_pl", 0)
        roi = c.get("roi_pct")
        rec = c.get("record", "0-0")
        roi_str = f" · {roi:+.1f}% ROI" if isinstance(roi, (int, float)) else ""
        lines.append(f"{rank} **{c.get('username','capper')}** — {units:+.2f}u ({rec}){roi_str}")

    embed = discord.Embed(
        title="🏆 Capper Leaderboard",
        description="\n".join(lines),
        color=BRAND_COLOR,
        timestamp=now_utc(),
    )
    label = "units won" if sort_val == "units" else "win %"
    footer = f"Ranked by {label}"
    if data.get("building"):
        footer += f" • {data['building']} still building a record"
    embed.set_footer(text=footer)
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="tournament", description="The tournament leaderboard — standings for the active Capper Showdown")
@app_commands.checks.cooldown(8, 60.0, key=lambda i: i.user.id)  # db read
@app_commands.describe(sort="Rank by units won (default) or win %")
@app_commands.choices(sort=[
    app_commands.Choice(name="Units", value="units"),
    app_commands.Choice(name="Win %", value="winpct"),
])
async def tournament_command(interaction: discord.Interaction,
                             sort: app_commands.Choice[str] | None = None):
    await interaction.response.defer()
    sort_val = sort.value if sort else "units"
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/capper/tournament",
                                    params={"sort": sort_val}, timeout=20)
        except Exception:
            log.exception("tournament failed")
            await interaction.followup.send("Couldn't load the tournament board right now — try again shortly.")
            return

    meta = data.get("tournament") or {}
    tname = meta.get("name") or "Capper Showdown"
    if data.get("error"):
        await interaction.followup.send(f"Tournament board error: `{data['error']}`")
        return
    cappers = data.get("cappers", [])
    if not cappers:
        building = data.get("building", 0)
        msg = f"No ranked entries in **{tname}** yet — standings appear once picks are graded."
        if building:
            msg += f" ({building} building a record.)"
        await interaction.followup.send(msg)
        return

    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, c in enumerate(cappers):
        rank = medals[i] if i < 3 else f"**{i+1}.**"
        units = c.get("units_pl", 0)
        roi = c.get("roi_pct")
        rec = c.get("record", "0-0")
        roi_str = f" · {roi:+.1f}% ROI" if isinstance(roi, (int, float)) else ""
        lines.append(f"{rank} **{c.get('username','capper')}** — {units:+.2f}u ({rec}){roi_str}")

    embed = discord.Embed(
        title=f"🏆 {tname} — Leaderboard",
        description="\n".join(lines),
        color=BRAND_COLOR,
        timestamp=now_utc(),
    )
    label = "units won" if sort_val == "units" else "win %"
    foot = f"Ranked by {label}"
    start = (meta.get("start_at") or "")[:10]
    if start:
        foot += f" • since {start}"
    end = (meta.get("end_at") or "")
    if end:
        foot += f" • ends {end[:10]}"
    if data.get("building"):
        foot += f" • {data['building']} still building"
    embed.set_footer(text=foot)
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="tournamentreset", description="(Staff) Start a fresh tournament — resets the leaderboard window to now")
@app_commands.describe(name="Optional name, e.g. 'August Showdown'",
                       ends="Optional end date (ISO), e.g. 2026-08-31")
async def tournamentreset_command(interaction: discord.Interaction,
                                  name: str | None = None, ends: str | None = None):
    perms = getattr(interaction.user, "guild_permissions", None)
    if not perms or not (perms.manage_guild or perms.administrator):
        await interaction.response.send_message("That's a staff-only command.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    body = {}
    if name:
        body["name"] = name
    if ends:
        body["end_at"] = ends
    async with aiohttp.ClientSession() as session:
        try:
            data = await post_json(session, "/api/capper/tournament/reset", body=body, timeout=20)
        except Exception:
            log.exception("tournament reset failed")
            await interaction.followup.send("Couldn't reset the tournament — try again shortly.", ephemeral=True)
            return
    if not data.get("ok"):
        err = data.get("error") or "unknown error"
        await interaction.followup.send(f"Reset failed: `{err}`", ephemeral=True)
        return
    t = data.get("tournament") or {}
    start = (t.get("start_at") or "")[:19].replace("T", " ")
    if t.get("name"):
        msg = f"✅ **{t['name']}** started — window opens **{start} UTC**"
    else:
        msg = f"✅ Tournament reset — new window opens **{start} UTC**"
    if t.get("end_at"):
        msg += f", ends **{t['end_at'][:10]}**"
    msg += ". The board is clean now; past picks stay in all-time stats."
    await interaction.followup.send(msg, ephemeral=True)


@bot.tree.command(name="postdaily", description="(Staff) Post the daily model card now")
async def postdaily_command(interaction: discord.Interaction):
    perms = getattr(interaction.user, "guild_permissions", None)
    if not perms or not (perms.manage_guild or perms.administrator):
        await interaction.response.send_message(
            "That's a staff-only command.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    ok, reason = await post_daily_card()
    await interaction.followup.send(
        "Posted the daily card." if ok else f"Couldn't post — {reason}",
        ephemeral=True,
    )


async def build_room_embed(days: int = 7):
    """The community's combined record — every tracked pick as one capper."""
    async with aiohttp.ClientSession() as session:
        try:
            data = await fetch_json(session, "/api/capper/community",
                                    params={"days": days}, timeout=25)
        except Exception:
            log.exception("room record fetch failed")
            return None

    if not data.get("total"):
        return discord.Embed(
            title="🏟️ The Room",
            description=("No tracked picks in this window yet. Use `/track [team]` "
                         "and the room's record starts building."),
            color=BRAND_COLOR, timestamp=now_utc(),
        )

    units = data.get("units_pl")
    roi = data.get("roi_pct")
    win_pct = data.get("win_pct")
    window = f"last {days} days" if days else "all time"

    embed = discord.Embed(
        title="🏟️ The Room — Community Record",
        description=(f"Every pick tracked in this server, combined ({window}).\n"
                     f"**{data.get('cappers', 0)}** capper(s) · "
                     f"**{data.get('total', 0)}** picks tracked"),
        color=BRAND_COLOR, timestamp=now_utc(),
    )
    embed.add_field(name="Record", value=data.get("record", "0-0"), inline=True)
    embed.add_field(name="Win %", value=f"{win_pct}%" if win_pct is not None else "—", inline=True)
    embed.add_field(name="Pending", value=str(data.get("pending", 0)), inline=True)
    embed.add_field(name="Units", value=f"{units:+.2f}u" if isinstance(units, (int, float)) else "—", inline=True)
    embed.add_field(name="ROI", value=f"{roi:+.1f}%" if isinstance(roi, (int, float)) else "—", inline=True)

    by_sport = data.get("by_sport") or {}
    ranked = sorted(by_sport.items(), key=lambda kv: (kv[1].get("units_pl") or 0), reverse=True)
    lines = []
    for sp, s in ranked[:5]:
        emoji, label, _ = SPORT_LABEL_MAP.get(sp, ("", sp.upper(), ""))
        if (s.get("wins", 0) + s.get("losses", 0)) > 0:
            lines.append(f"{emoji} **{label}** — {s.get('record','0-0')} · {s.get('units_pl',0):+.2f}u")
    if lines:
        embed.add_field(name="Where the room is winning", value="\n".join(lines), inline=False)

    hot = data.get("hot_picks") or []
    if hot:
        embed.add_field(
            name="🔥 Most tracked right now",
            value="\n".join(f"**{h['pick']}** — {h['count']} cappers" for h in hot[:3]),
            inline=False,
        )
    embed.set_footer(text="Track your plays with /track • Line Logic")
    return embed


TICKET_KINDS = {
    "suggestion": ("💡", "Suggestion"),
    "bug": ("🐛", "Bug / something broken"),
    "report": ("🚨", "Report a member"),
    "other": ("📩", "Other"),
}


async def _create_ticket(interaction: discord.Interaction, kind: str,
                         subject: str, details: str):
    """Shared ticket creation — used by both the button panel and /ticket."""
    emoji, label = TICKET_KINDS.get(kind, ("📩", "Ticket"))
    kind_label = f"{emoji} {label}"

    if not TICKETS_CHANNEL_ID:
        await interaction.followup.send(
            "Tickets aren't set up yet — staff need to set CHANNEL_TICKETS.", ephemeral=True)
        return
    channel = bot.get_channel(TICKETS_CHANNEL_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(TICKETS_CHANNEL_ID)
        except Exception as e:
            await interaction.followup.send(f"Couldn't open the ticket channel: {e}", ephemeral=True)
            return

    embed = discord.Embed(
        title=f"{kind_label} — {subject[:200]}",
        description=details[:3500],
        color=BRAND_COLOR,
        timestamp=now_utc(),
    )
    embed.set_author(name=str(interaction.user),
                     icon_url=getattr(interaction.user.display_avatar, "url", None))
    embed.set_footer(text=f"User ID: {interaction.user.id}")

    try:
        msg = await channel.send(embed=embed)
    except discord.Forbidden:
        await interaction.followup.send(
            "I can't post in the ticket channel — staff need to give LineBot access there.",
            ephemeral=True)
        return

    thread = None
    try:
        thread = await msg.create_thread(name=f"{kind}-{interaction.user.name}"[:90],
                                         auto_archive_duration=10080)
        await thread.add_user(interaction.user)
        await thread.send(
            f"{interaction.user.mention} thanks — staff will pick this up here. "
            "Add anything else you think helps.")
    except Exception:
        log.warning("ticket thread creation failed", exc_info=True)

    if OWNER_USER_ID:
        try:
            owner = bot.get_user(OWNER_USER_ID) or await bot.fetch_user(OWNER_USER_ID)
            link = (thread.jump_url if thread else msg.jump_url)
            dm = discord.Embed(
                title=f"{kind_label} from {interaction.user}",
                description=f"**{subject[:200]}**\n\n{details[:1500]}",
                color=BRAND_COLOR, timestamp=now_utc(),
            )
            dm.add_field(name="Open it", value=link, inline=False)
            await owner.send(embed=dm)
        except discord.Forbidden:
            log.warning("ticket DM blocked — owner has DMs closed")
        except Exception:
            log.warning("ticket DM failed", exc_info=True)

    await interaction.followup.send(
        f"Ticket opened{' — ' + thread.mention if thread else ''}. Staff will follow up there.",
        ephemeral=True)


class TicketModal(discord.ui.Modal):
    """The popup form the member fills in after clicking a button."""
    def __init__(self, kind: str):
        emoji, label = TICKET_KINDS.get(kind, ("📩", "Ticket"))
        super().__init__(title=f"{label}"[:45])
        self.kind = kind
        self.subject = discord.ui.TextInput(
            label="Subject", placeholder="One line — what's this about?", max_length=100)
        self.details = discord.ui.TextInput(
            label="Details", style=discord.TextStyle.paragraph,
            placeholder="Tell us what's going on. Include anything that helps.",
            max_length=1500)
        self.add_item(self.subject)
        self.add_item(self.details)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await _create_ticket(interaction, self.kind,
                             self.subject.value, self.details.value)


class TicketPanel(discord.ui.View):
    """Persistent button panel — survives bot restarts via fixed custom_ids."""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Suggestion", emoji="💡",
                       style=discord.ButtonStyle.primary, custom_id="ll_ticket:suggestion")
    async def _suggestion(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(TicketModal("suggestion"))

    @discord.ui.button(label="Bug", emoji="🐛",
                       style=discord.ButtonStyle.secondary, custom_id="ll_ticket:bug")
    async def _bug(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(TicketModal("bug"))

    @discord.ui.button(label="Report", emoji="🚨",
                       style=discord.ButtonStyle.danger, custom_id="ll_ticket:report")
    async def _report(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(TicketModal("report"))

    @discord.ui.button(label="Other", emoji="📩",
                       style=discord.ButtonStyle.secondary, custom_id="ll_ticket:other")
    async def _other(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(TicketModal("other"))


@bot.tree.command(name="announce", description="(Staff) Post a website/product update to #website-updates")
@app_commands.describe(title="Headline for the update", body="What changed and why it matters",
                       ping="Ping @everyone? Use sparingly — big releases only")
async def announce_command(interaction: discord.Interaction, title: str, body: str,
                           ping: bool = False):
    perms = getattr(interaction.user, "guild_permissions", None)
    if not perms or not (perms.manage_guild or perms.administrator):
        await interaction.response.send_message("That's a staff-only command.", ephemeral=True)
        return
    if not WEBSITE_UPDATES_CHANNEL_ID:
        await interaction.response.send_message(
            "CHANNEL_WEBSITE_UPDATES isn't set.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    channel = bot.get_channel(WEBSITE_UPDATES_CHANNEL_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(WEBSITE_UPDATES_CHANNEL_ID)
        except Exception as e:
            await interaction.followup.send(f"Couldn't load the channel: {e}", ephemeral=True)
            return
    embed = discord.Embed(
        title=f"🚀 {title[:240]}",
        description=body[:3800].replace("\\n", "\n"),
        color=BRAND_COLOR, timestamp=now_utc(),
    )
    embed.set_footer(text="Line Logic • thelinelogic.com")
    try:
        await channel.send(content="@everyone" if ping else None, embed=embed)
    except discord.Forbidden:
        await interaction.followup.send("Can\'t post there — check LineBot\'s permissions.", ephemeral=True)
        return
    await interaction.followup.send("Update posted.", ephemeral=True)


@bot.tree.command(name="postresults", description="(Staff) Post the results recap now")
async def postresults_command(interaction: discord.Interaction):
    perms = getattr(interaction.user, "guild_permissions", None)
    if not perms or not (perms.manage_guild or perms.administrator):
        await interaction.response.send_message("That's a staff-only command.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    ok, reason = await post_results_recap()
    await interaction.followup.send(
        "Posted the results recap." if ok else f"Couldn't post — {reason}", ephemeral=True)


@bot.tree.command(name="scanedges", description="(Staff) Scan the board and post any new edge alerts")
async def scanedges_command(interaction: discord.Interaction):
    perms = getattr(interaction.user, "guild_permissions", None)
    if not perms or not (perms.manage_guild or perms.administrator):
        await interaction.response.send_message("That's a staff-only command.", ephemeral=True)
        return
    if not (EDGE_ALERTS_CHANNEL_ID or EDGE_CHANNEL_ID):
        await interaction.response.send_message("No alert channel set (CHANNEL_WHALE_ALERTS / CHANNEL_EDGE_ALERTS).", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    n = await scan_edge_alerts()
    await interaction.followup.send(
        f"Posted {n} edge alert(s)." if n else
        f"No new plays at or above +{EDGE_MIN:.0f}% edge right now.", ephemeral=True)


@bot.tree.command(name="ticketpanel", description="(Staff) Post the ticket button panel in this channel")
async def ticketpanel_command(interaction: discord.Interaction):
    perms = getattr(interaction.user, "guild_permissions", None)
    if not perms or not (perms.manage_guild or perms.administrator):
        await interaction.response.send_message("That's a staff-only command.", ephemeral=True)
        return
    embed = discord.Embed(
        title="📩 Open a Ticket",
        description=("Need something? Pick the option that fits and a short form will "
                     "pop up. Your ticket is **private** — only you and staff can see it, "
                     "and we'll reply in your own thread.\n\n"
                     "💡 **Suggestion** — an idea to make the server or model better\n"
                     "🐛 **Bug** — something broken on the site, bot, or Discord\n"
                     "🚨 **Report** — a member issue that needs staff attention\n"
                     "📩 **Other** — anything else"),
        color=BRAND_COLOR,
    )
    embed.set_footer(text="Line Logic • we read every one")
    await interaction.response.send_message(embed=embed, view=TicketPanel())


@bot.tree.command(name="ticket", description="Open a private ticket with staff — suggestions, bugs, or issues")
@app_commands.describe(subject="Short summary", details="What's going on?")
@app_commands.choices(kind=[
    app_commands.Choice(name="Suggestion", value="suggestion"),
    app_commands.Choice(name="Bug / something broken", value="bug"),
    app_commands.Choice(name="Report a member", value="report"),
    app_commands.Choice(name="Other", value="other"),
])
async def ticket_command(interaction: discord.Interaction, subject: str, details: str,
                         kind: app_commands.Choice[str] | None = None):
    await interaction.response.defer(ephemeral=True)
    await _create_ticket(interaction, kind.value if kind else "other", subject, details)


@bot.tree.command(name="room", description="The community's combined record — every tracked pick together")
@app_commands.checks.cooldown(8, 60.0, key=lambda i: i.user.id)  # db read
@app_commands.describe(days="Window in days (0 = all time, default 7)")
async def room_command(interaction: discord.Interaction, days: int = 7):
    await interaction.response.defer()
    embed = await build_room_embed(max(0, min(days, 365)))
    if embed is None:
        await interaction.followup.send("Couldn't pull the room record right now — try again shortly.")
        return
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="permcheck", description="(Staff) Show what LineBot can actually do in a channel")
@app_commands.describe(channel="Channel to check (defaults to this one)")
async def permcheck_command(interaction: discord.Interaction,
                            channel: discord.TextChannel | None = None):
    perms = getattr(interaction.user, "guild_permissions", None)
    if not perms or not (perms.manage_guild or perms.administrator):
        await interaction.response.send_message("That's a staff-only command.", ephemeral=True)
        return
    ch = channel or interaction.channel
    me = interaction.guild.me
    p = ch.permissions_for(me)
    checks = [
        ("View Channel", p.view_channel),
        ("Send Messages", p.send_messages),
        ("Embed Links", p.embed_links),
        ("Read Message History", p.read_message_history),
        ("Mention Everyone (role pings)", p.mention_everyone),
        ("Manage Roles (server-wide)", me.guild_permissions.manage_roles),
    ]
    lines = [f"{'✅' if ok else '❌'} {name}" for name, ok in checks]
    cat = ch.category.name if ch.category else "— none —"
    synced = "yes" if (ch.category and ch.permissions_synced) else "no"
    body = (f"**#{ch.name}**\nCategory: {cat} · Synced to category: {synced}\n\n"
            + "\n".join(lines))
    await interaction.response.send_message(body, ephemeral=True)


@bot.tree.command(name="verifyall", description="(Staff) Give the Verified Member role to everyone who doesn't have it")
async def verifyall_command(interaction: discord.Interaction):
    perms = getattr(interaction.user, "guild_permissions", None)
    if not perms or not (perms.manage_guild or perms.administrator):
        await interaction.response.send_message("That's a staff-only command.", ephemeral=True)
        return
    if not VERIFIED_ROLE_ID:
        await interaction.response.send_message(
            "VERIFIED_ROLE_ID isn't set in the bot's environment.", ephemeral=True)
        return

    guild = interaction.guild
    role = guild.get_role(VERIFIED_ROLE_ID) if guild else None
    if role is None:
        await interaction.response.send_message(
            f"Couldn't find the Verified Member role (`{VERIFIED_ROLE_ID}`).", ephemeral=True)
        return
    if guild.me.top_role <= role:
        await interaction.response.send_message(
            "LineBot's role sits below Verified Member, so it can't assign it. "
            "Drag LineBot above it in Server Settings → Roles, then run this again.",
            ephemeral=True)
        return

    await interaction.response.send_message(
        "Starting the backfill — this runs in the background and can take a few "
        "minutes on a large server. I'll report back here when it's done.",
        ephemeral=True)

    async def _run_backfill():
        added = skipped = failed = 0
        try:
            # Load the member list from the gateway in one pass (fast, cached),
            # rather than streaming the HTTP endpoint while also writing roles —
            # interleaving those two makes Discord throttle aggressively.
            if not guild.chunked:
                await guild.chunk(cache=True)
            members = list(guild.members)
            todo = [m for m in members if not m.bot and role not in m.roles]
            total = len(todo)
            await bot_log(f"Verified backfill starting — {total} member(s) need the role.")

            for i, member in enumerate(todo, 1):
                try:
                    await member.add_roles(role, reason="Verified Member backfill")
                    added += 1
                except discord.Forbidden:
                    failed += 1
                except discord.HTTPException as e:
                    failed += 1
                    if e.status == 429:          # rate limited — ease off
                        await asyncio.sleep(5)
                except Exception:
                    failed += 1
                await asyncio.sleep(0.25)
                if i % 50 == 0:
                    await bot_log(f"Verified backfill: {i}/{total} processed ({added} added).")
            skipped = len(members) - total
        except Exception:
            log.exception("verifyall backfill failed")

        summary = (f"✅ Verified Member backfill complete — **{added}** added, "
                   f"{skipped} already had it or were bots"
                   + (f", {failed} failed" if failed else "") + ".")
        try:
            await interaction.followup.send(summary, ephemeral=True)
        except Exception:
            pass
        await bot_log(summary)

    asyncio.create_task(_run_backfill())


@bot.tree.command(name="ladder", description="The Ladder Challenge — current rung, bankroll, and today's leg")
@app_commands.checks.cooldown(8, 60.0, key=lambda i: i.user.id)  # db read
async def ladder_command(interaction: discord.Interaction):
    await interaction.response.defer()
    embed, _ = await build_ladder_embed()
    if embed is None:
        await interaction.followup.send("Couldn't reach the ladder right now — try again shortly.")
        return
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="postladder", description="(Staff) Post the Ladder Challenge card now")
async def postladder_command(interaction: discord.Interaction):
    perms = getattr(interaction.user, "guild_permissions", None)
    if not perms or not (perms.manage_guild or perms.administrator):
        await interaction.response.send_message("That's a staff-only command.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    ok, reason = await post_ladder_card()
    await interaction.followup.send(
        "Posted the ladder card." if ok else f"Couldn't post — {reason}", ephemeral=True)


@bot.tree.command(name="postcappers", description="(Staff) Post the capper leaderboard now")
async def postcappers_command(interaction: discord.Interaction):
    perms = getattr(interaction.user, "guild_permissions", None)
    if not perms or not (perms.manage_guild or perms.administrator):
        await interaction.response.send_message("That's a staff-only command.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    ok, reason = await post_capper_leaderboard()
    await interaction.followup.send(
        "Posted the capper leaderboard." if ok else f"Couldn't post — {reason}",
        ephemeral=True,
    )


@bot.tree.command(name="botusage", description="(Staff) Command usage — what's being run and what's costing AI credits")
async def botusage_command(interaction: discord.Interaction):
    perms = getattr(interaction.user, "guild_permissions", None)
    if not perms or not (perms.manage_guild or perms.administrator):
        await interaction.response.send_message("That's a staff-only command.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    cmds = _usage["commands"]
    if not cmds:
        await interaction.followup.send("No command usage recorded yet.", ephemeral=True)
        return
    total = sum(cmds.values())
    ai_total = sum(_usage["ai_calls"].values())
    err_total = sum(_usage["errors"].values())

    e = discord.Embed(
        title="Command usage",
        description=f"Since {(_usage['since'] or '')[:10]} \u00b7 **{total}** total invocations",
        color=LL.INFO if hasattr(LL, "INFO") else BRAND_COLOR,
        timestamp=now_utc(),
    )
    # most-used commands, AI ones flagged
    top = sorted(cmds.items(), key=lambda kv: kv[1], reverse=True)[:12]
    lines = []
    for name, n in top:
        tag = " \U0001F9E0" if name in _AI_COMMANDS else ""      # brain = costs AI
        errs = _usage["errors"].get(name, 0)
        etag = f" \u00b7 {errs} err" if errs else ""
        lines.append(f"`/{name}`{tag} \u2014 **{n}**{etag}")
    e.add_field(name="Most used (\U0001F9E0 = hits the AI)", value="\n".join(lines), inline=False)

    e.add_field(name="AI-backed calls",
                value=f"**{ai_total}** of {total} ({round(100*ai_total/total)}%) \u2014 these are what cost money",
                inline=True)
    e.add_field(name="Errored / mistyped",
                value=f"**{err_total}** ({round(100*err_total/total)}%)",
                inline=True)

    # heaviest users — spot a single spammer
    users = sorted(_usage["by_user"].items(), key=lambda kv: kv[1], reverse=True)[:3]
    if users:
        u = "\n".join(f"<@{uid}> \u2014 {n}" for uid, n in users)
        e.add_field(name="Heaviest users", value=u, inline=False)

    e.set_footer(text="Resets only if usage_stats.json is deleted \u00b7 /botusage")
    await interaction.followup.send(embed=e, ephemeral=True)


@bot.tree.command(name="record", description="Line Logic's verified track record, units, and ROI")
@app_commands.checks.cooldown(8, 60.0, key=lambda i: i.user.id)  # db read
async def record_command(interaction: discord.Interaction):
    await interaction.response.defer()
    async with aiohttp.ClientSession() as session:
        try:
            # Same endpoint that powers the website Track Record page
            data = await fetch_json(session, "/api/accuracy", params={"days": 30}, timeout=25)
        except Exception:
            log.exception("accuracy lookup failed")
            await interaction.followup.send("Performance data isn't available right now.")
            return

    ov = data.get("overall", {})
    by_sport = data.get("by_sport", {})
    if not ov:
        await interaction.followup.send("Performance data isn't available right now.")
        return

    at_w = ov.get("alltime_wins", 0)
    at_l = ov.get("alltime_losses", 0)
    at_pct = ov.get("alltime_pct")
    units = ov.get("units_30d")
    roi = ov.get("roi_30d")
    n_sports = len(by_sport)

    desc = f"**{at_pct}%** all-time · {at_w}-{at_l} across {n_sports} sports"
    if isinstance(units, (int, float)):
        desc += f"\n**{units:+.2f}u** on graded wagers (30d)"

    official = None
    try:
        async with aiohttp.ClientSession() as session:
            official = (await fetch_json(session, "/api/plays", timeout=20)).get("record")
    except Exception:
        official = None
    if official and (official.get("w") or official.get("l")):
        ou = official.get("units") or 0
        roi_o = official.get("roi_pct")
        bc = official.get("beat_close_pct")
        desc = (f"**Official plays: {official['w']}-{official['l']}"
                f"{'-' + str(official['pushes']) if official.get('pushes') else ''} · {ou:+.2f}u**"
                f"{f' · {roi_o:+.1f}% ROI' if isinstance(roi_o, (int, float)) else ''}"
                f"{f' · beat the close {bc:g}%' if isinstance(bc, (int, float)) else ''}"
                f"\nLocked when posted, graded at the posted price. Full record: {SITE_URL}/#verify"
                f"\n\nEvery model pick, graded: " + desc)
    embed = discord.Embed(
        title="📈 Line Logic — Verified Track Record",
        description=desc,
        color=LL.for_units(units) if isinstance(units, (int, float)) else LL.RECAP,
        timestamp=now_utc(),
    )

    SPORT_LABEL = {
        "mlb": "⚾ MLB", "nba": "🏀 NBA", "wnba": "👟 WNBA", "nfl": "🏈 NFL",
        "nhl": "🏒 NHL", "ncaaf": "🏟️ NCAA FB", "ncaab": "🎓 NCAA BB",
        "ncaabb": "⚾ NCAA Baseball", "soccer": "⚽ Soccer", "tennis": "🎾 Tennis",
        "ufc": "🥊 UFC", "golf": "⛳ Golf",
    }
    # rank sports by all-time wins so the biggest bodies of work show first
    ranked = sorted(by_sport.items(),
                    key=lambda kv: (kv[1].get("alltime_wins") or 0), reverse=True)
    shown = 0
    for sp, s in ranked:
        if shown >= 8:
            break
        label = SPORT_LABEL.get(sp, sp.upper())
        aw = s.get("alltime_wins", 0)
        al = s.get("alltime_losses", 0)
        apct = s.get("alltime_pct")
        u = s.get("units_30d")
        roi_s = s.get("roi_30d")
        priced = s.get("priced_30d", 0)
        if priced and isinstance(u, (int, float)):
            val = f"{aw}-{al} ({apct}%) · **{u:+.2f}u** · {roi_s:+.1f}% ROI on {priced} wagers (30d)"
        else:
            val = f"{aw}-{al} ({apct}%) · +EV wagers building"
        embed.add_field(name=label, value=val, inline=False)
        shown += 1

    embed.set_footer(text="Verified across every graded pick • thelinelogic.com")
    await interaction.followup.send(embed=embed)


_STOCK_DISCLAIMER = ("Educational, paper-traded model signals — not financial advice. "
                     "Consult a licensed advisor before investing.")


@bot.tree.command(name="stock", description="Market quote, or the day's hot pick if no ticker given")
@app_commands.checks.cooldown(6, 60.0, key=lambda i: i.user.id)  # markets
@app_commands.describe(symbol="Optional ticker, e.g. NVDA. Leave blank for the Hot Pick of the Day.")
async def stock_command(interaction: discord.Interaction, symbol: str = ""):
    await interaction.response.defer(ephemeral=is_private("stock"))
    symbol = symbol.upper().strip()

    async with aiohttp.ClientSession() as session:
        # No ticker -> the paper-model's "Hot Pick of the Day" (/api/stocks/hotpick)
        if not symbol:
            try:
                data = await fetch_json(session, "/api/stocks/hotpick", timeout=30)
            except Exception:
                log.exception("hotpick failed")
                await _reply(interaction, "stock", "Market data isn't available right now.")
                return
            hot = data.get("hot")
            if not hot:
                await _reply(interaction, "stock", 
                    "Nothing trending up steadily today — the model is holding its paper positions.\n"
                    f"_{_STOCK_DISCLAIMER}_"
                )
                return
            embed = discord.Embed(
                title=f"🔥 Hot Pick of the Day — {hot.get('ticker', '')}",
                description=hot.get("name", ""),
                color=LL.RECAP,
                timestamp=now_utc(),
            )
            embed.add_field(name="Price", value=f"${hot.get('price', '—')}", inline=True)
            embed.add_field(name=f"Last {hot.get('days', '?')} sessions", value=f"+{hot.get('pct', '—')}%", inline=True)
            embed.add_field(name="Up days", value=f"{hot.get('up_days', '—')}/{hot.get('days', '—')}", inline=True)
            vr = hot.get("vol_ratio")
            if isinstance(vr, (int, float)) and vr >= 1.2:
                embed.add_field(name="Volume", value=f"{round((vr - 1) * 100)}% above usual", inline=True)
            embed.set_footer(text=_STOCK_DISCLAIMER)
            await _reply(interaction, "stock", embed=embed)
            return

        # Ticker given -> on-demand quote (/api/stocks/quote)
        try:
            data = await fetch_json(session, "/api/stocks/quote", params={"symbol": symbol, "range": "1D"}, timeout=25)
        except Exception:
            log.exception("stock quote failed for %s", symbol)
            await _reply(interaction, "stock", f"Couldn't pull a quote for **{symbol}** right now.")
            return

    if data.get("error"):
        await _reply(interaction, "stock", f"No price data for **{symbol}**.")
        return

    chg = data.get("change_pct")
    up = isinstance(chg, (int, float)) and chg >= 0
    chg_str = f"{chg:+.2f}%" if isinstance(chg, (int, float)) else "—"
    embed = discord.Embed(
        title=f"📈 {data.get('symbol', symbol)} — {data.get('name', '')}",
        color=LL.WIN if up else LL.LOSS,
        timestamp=now_utc(),
    )
    embed.add_field(name="Price", value=f"${data.get('price', '—')}", inline=True)
    embed.add_field(name="Change (1D)", value=f"{'▲' if up else '▼'} {chg_str}", inline=True)
    embed.set_footer(text=_STOCK_DISCLAIMER)
    await _reply(interaction, "stock", embed=embed)


@bot.event
async def on_ready():
    _usage_load()
    guild = discord.Object(id=GUILD_ID)
    # Commands are defined globally; copy them into this guild so they register
    # instantly (guild syncs are immediate; pure-global syncs can take ~1 hour).
    # Persistent ticket buttons keep working across restarts
    try:
        bot.add_view(TicketPanel())
    except Exception:
        log.warning("ticket panel view registration failed", exc_info=True)
    try:
        bot.add_dynamic_items(TrackPlayButton)       # "Track it" works across restarts
    except Exception:
        log.warning("track button registration failed", exc_info=True)
    _plays_state_load()
    bot.tree.copy_global_to(guild=guild)
    synced = await bot.tree.sync(guild=guild)
    log.info("Logged in as %s. Synced %d commands to guild %s", bot.user, len(synced), GUILD_ID)
    if DAILY_POST_ENABLED and not daily_post_loop.is_running():
        daily_post_loop.start()
        log.info("Daily post scheduled for %02d:00 UTC", DAILY_POST_HOUR_UTC)
    if RESULTS_POST_ENABLED and not results_post_loop.is_running():
        results_post_loop.start()
        log.info("Results recap scheduled for %02d:00 UTC", RESULTS_POST_HOUR_UTC)
    if (GRADED_FEED_ENABLED and CHANNEL_IDS.get("graded_results")
            and not graded_results_feed.is_running()):
        graded_results_feed.start()
        log.info("Graded-results feed every %d min (wins AND losses)",
                 GRADED_FEED_INTERVAL_MIN)
    if (TENNIS_DIGEST_ENABLED and CHANNEL_IDS.get("tennis_digest")
            and not tennis_digest_loop.is_running()):
        tennis_digest_loop.start()
        log.info("Tennis digest scheduled for %02d:00 UTC (ATP/WTA)", TENNIS_DIGEST_HOUR_UTC)
    if EDGE_ALERTS_ENABLED and (EDGE_ALERTS_CHANNEL_ID or EDGE_CHANNEL_ID) and not edge_alert_loop.is_running():
        edge_alert_loop.start()
        log.info("Alerts every %d min (edge>=%.0f%%, whale>=%.0f%%)", EDGE_ALERT_INTERVAL_MIN, EDGE_MIN, WHALE_MIN)
    if PLAYS_FEED_ENABLED and PLAYS_CHANNEL_ID and not plays_feed_loop.is_running():
        plays_feed_loop.start()
        log.info("Official plays feed every %d min -> channel %s", PLAYS_FEED_INTERVAL_MIN, PLAYS_CHANNEL_ID)
    if LADDER_POST_ENABLED and not ladder_post_loop.is_running():
        ladder_post_loop.start()
        log.info("Ladder post scheduled for %02d:10 UTC", LADDER_POST_HOUR_UTC)
    if WEEKLY_POST_ENABLED and not weekly_capper_loop.is_running():
        weekly_capper_loop.start()
        log.info("Weekly capper leaderboard scheduled for %02d:00 UTC (weekday %d)",
                 WEEKLY_POST_HOUR_UTC, WEEKLY_POST_WEEKDAY)


async def bot_log(message: str):
    if not BOT_LOGS_CHANNEL_ID:
        return
    channel = bot.get_channel(BOT_LOGS_CHANNEL_ID)
    if channel:
        await channel.send(f"`{now_utc().strftime('%Y-%m-%d %H:%M UTC')}` {message}")


@bot.event
async def on_member_join(member: discord.Member):
    guild = member.guild
    member_count = guild.member_count

    if VERIFIED_ROLE_ID:
        role = guild.get_role(VERIFIED_ROLE_ID)
        if role:
            try:
                await member.add_roles(role, reason="Auto-verified on join")
            except discord.Forbidden:
                log.warning("Missing permission to assign Verified role — check bot role position")

    if WELCOME_CHANNEL_ID:
        channel = bot.get_channel(WELCOME_CHANNEL_ID)
        if channel:
            embed = discord.Embed(
                title=f"👋 Welcome, {member.display_name}!",
                description=(
                    "Welcome to Line Logic 📊\n\n"
                    "Before you get started:\n"
                    "1️⃣ Read the rules\n"
                    "2️⃣ Pick your sports in the roles channel\n"
                    "3️⃣ Check the daily model\n\n"
                    f"You're member **#{member_count}**. Glad to have you."
                ),
                color=BRAND_COLOR,
                timestamp=now_utc(),
            )
            embed.set_thumbnail(url=member.display_avatar.url)
            await channel.send(embed=embed)

    await bot_log(f"👤 {member} joined — now {member_count} members")


@bot.event
async def on_member_remove(member: discord.Member):
    await bot_log(f"👋 {member} left — now {member.guild.member_count} members")


# ---------- Inbound webhook server ----------
# Your backend calls these to auto-post the daily model card and results.
# Include "notify_sport" in the payload (e.g. "mlb") to auto-ping the right
# notify role instead of pinging everyone.

routes = web.RouteTableDef()


def check_secret(request: web.Request) -> bool:
    if not WEBHOOK_SHARED_SECRET:
        return True
    return request.headers.get("X-Webhook-Secret") == WEBHOOK_SHARED_SECRET


@routes.post("/post/{channel_key}")
async def post_to_channel(request: web.Request):
    """
    curl -X POST https://your-bot.up.railway.app/post/daily_model \
      -H "X-Webhook-Secret: $WEBHOOK_SHARED_SECRET" \
      -H "Content-Type: application/json" \
      -d '{"title": "MLB — Braves ML", "description": "Model Probability: 61% | Market: +105 | Edge: +8.7% | Confidence: B+",
           "notify_sport": "mlb"}'
    """
    if not check_secret(request):
        return web.json_response({"error": "unauthorized"}, status=401)

    channel_key = request.match_info["channel_key"]
    channel_id = CHANNEL_IDS.get(channel_key)
    if not channel_id:
        return web.json_response({"error": f"unknown channel_key '{channel_key}'"}, status=400)

    payload = await request.json()
    channel = bot.get_channel(channel_id)
    if channel is None:
        return web.json_response({"error": "bot cannot see that channel"}, status=500)

    embed = discord.Embed(
        title=payload.get("title", ""),
        description=payload.get("description", ""),
        color=BRAND_COLOR,
        timestamp=now_utc(),
    )
    for f in payload.get("fields", []):
        embed.add_field(name=f.get("name", ""), value=f.get("value", ""), inline=f.get("inline", False))
    embed.set_footer(text="Line Logic • thelinelogic.com")

    content = role_mention(payload.get("notify_sport", "")) if payload.get("notify_sport") else None
    await channel.send(content=content, embed=embed)
    return web.json_response({"ok": True})


# --- Premium role sync — DISABLED in v1. Uncomment when you activate Whop/premium. ---
#
# @routes.post("/premium/webhook")
# async def premium_webhook(request: web.Request):
#     if not check_secret(request):
#         return web.json_response({"error": "unauthorized"}, status=401)
#     payload = await request.json()
#     user_id = int(payload.get("discord_user_id", 0))
#     action = payload.get("action")
#     guild = bot.get_guild(GUILD_ID)
#     if guild is None or not user_id or not PREMIUM_ROLE_ID:
#         return web.json_response({"error": "misconfigured"}, status=500)
#     member = guild.get_member(user_id) or await guild.fetch_member(user_id)
#     role = guild.get_role(PREMIUM_ROLE_ID)
#     if action == "grant":
#         await member.add_roles(role, reason="Premium subscription active")
#     elif action == "revoke":
#         await member.remove_roles(role, reason="Premium subscription ended")
#     else:
#         return web.json_response({"error": "unknown action"}, status=400)
#     return web.json_response({"ok": True})


@routes.get("/health")
async def health(request: web.Request):
    return web.json_response({"ok": True, "bot_ready": bot.is_ready()})


async def start_web_server():
    app = web.Application()
    app.add_routes(routes)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    log.info("Webhook server listening on port %d", PORT)


async def main():
    async with bot:
        await start_web_server()
        await bot.start(DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
