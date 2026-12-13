"""
Telegram Economy + Games + Market + Admin bot
Stack: Python 3.10+, aiogram 3.x, aiosqlite
Owner/Admin panel: @developersingh7
"""
import asyncio, os, random, re, time, logging, html
from datetime import datetime, timedelta

import aiosqlite
from aiogram import Bot, Dispatcher, Router, F, BaseMiddleware
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode, ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart, CommandObject
from aiogram.types import (Message, CallbackQuery, InlineKeyboardButton,
                           ChatPermissions, BotCommand)
from aiogram.utils.keyboard import InlineKeyboardBuilder

# ───────────────────────── CONFIG ─────────────────────────
# Optional .env loader (for hosting panels without env-variable support)
try:
    for _l in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"), encoding="utf-8"):
        _l = _l.strip()
        if _l and not _l.startswith("#") and "=" in _l:
            _k, _v = _l.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
except FileNotFoundError:
    pass

TOKEN = os.getenv("BOT_TOKEN", "")
OWNER_USERNAME = os.getenv("OWNER_USERNAME", "developersingh7").lower().lstrip("@")
DB_PATH = os.getenv("DB_PATH", "bot.db")
SUPPORT_URL = os.getenv("SUPPORT_URL", f"https://t.me/{OWNER_USERNAME}")
UPDATES_URL = os.getenv("UPDATES_URL", f"https://t.me/{OWNER_USERNAME}")
MARKET_MINUTES = int(os.getenv("MARKET_MINUTES", "10"))   # price update interval
START_BAL, MAX_BET, FEE = 1000, 1_000_000, 0.015
SEP = "━━━━━━━━━━━━━━━━━━"
BOT_NAME = os.getenv("BOT_NAME", "ARENA GAMES")

logging.basicConfig(level=logging.INFO)
r = Router()
bot: Bot = None
BOT_USERNAME = ""
db: aiosqlite.Connection = None

STOCKS = {  # sym: (emoji, name, start price)
    "NXBK": ("🏦", "Nexus Bank", 3900),
    "AAPL": ("🍎", "Apple", 225),
    "NIFTY50": ("📊", "Nifty 50", 22800),
}
TITLES = {  # key: (label, price)
    "rookie": ("🥉 Rookie", 5_000), "gangster": ("😎 Gangster", 25_000),
    "don": ("👑 Don", 100_000), "legend": ("🔥 Legend", 500_000),
}
FLEX = {
    "watch": ("⌚ Gold Watch", 10_000), "car": ("🏎️ Sports Car", 150_000),
    "mansion": ("🏰 Mansion", 1_000_000), "jet": ("✈️ Private Jet", 5_000_000),
}

# ───────────────────────── DB HELPERS ─────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT, name TEXT,
 wallet INTEGER DEFAULT 0, bank INTEGER DEFAULT 0, last_daily INTEGER DEFAULT 0,
 streak INTEGER DEFAULT 0, kills INTEGER DEFAULT 0, wins INTEGER DEFAULT 0,
 losses INTEGER DEFAULT 0, dead_until INTEGER DEFAULT 0, last_rob INTEGER DEFAULT 0,
 last_kill INTEGER DEFAULT 0, title TEXT DEFAULT '', banned INTEGER DEFAULT 0,
 registered INTEGER DEFAULT 0, joined INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS holdings(uid INTEGER, sym TEXT, qty INTEGER, PRIMARY KEY(uid,sym));
CREATE TABLE IF NOT EXISTS items(uid INTEGER, item TEXT, qty INTEGER, PRIMARY KEY(uid,item));
CREATE TABLE IF NOT EXISTS prices(sym TEXT PRIMARY KEY, price REAL, prev REAL, base REAL);
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS chats(id INTEGER PRIMARY KEY, title TEXT);
CREATE TABLE IF NOT EXISTS warns(chat INTEGER, uid INTEGER, n INTEGER, PRIMARY KEY(chat,uid));
"""

async def execute(sql, args=()):
    cur = await db.execute(sql, args)
    await db.commit()
    return cur

async def fetchone(sql, args=()):
    cur = await db.execute(sql, args)
    return await cur.fetchone()

async def fetchall(sql, args=()):
    cur = await db.execute(sql, args)
    return await cur.fetchall()

def now(): return int(time.time())
def esc(s): return html.escape(str(s or ""))
def money(n): return f"₹{int(n):,}"
def mention(uid, name): return f'<a href="tg://user?id={uid}">{esc(name)}</a>'
def is_owner(user): return bool(user and user.username and user.username.lower() == OWNER_USERNAME)

async def get_user(tg):
    row = await fetchone("SELECT * FROM users WHERE id=?", (tg.id,))
    uname = (tg.username or "").lower()
    if not row:
        await execute("INSERT INTO users(id,username,name,wallet,joined) VALUES(?,?,?,?,?)",
                      (tg.id, uname, tg.full_name, START_BAL, now()))
    elif row["username"] != uname or row["name"] != tg.full_name:
        await execute("UPDATE users SET username=?, name=? WHERE id=?", (uname, tg.full_name, tg.id))
    return await fetchone("SELECT * FROM users WHERE id=?", (tg.id,))

async def wallet(uid):
    row = await fetchone("SELECT wallet FROM users WHERE id=?", (uid,))
    return row["wallet"] if row else 0

async def add_money(uid, amt):
    await execute("UPDATE users SET wallet=wallet+? WHERE id=?", (int(amt), uid))

async def debit(uid, amt):
    """Atomic: returns True only if the wallet had enough."""
    cur = await execute("UPDATE users SET wallet=wallet-? WHERE id=? AND wallet>=?", (amt, uid, amt))
    return cur.rowcount == 1

async def record(uid, win):
    col = "wins" if win else "losses"
    await execute(f"UPDATE users SET {col}={col}+1 WHERE id=?", (uid,))

async def setting(k, default="0"):
    row = await fetchone("SELECT v FROM settings WHERE k=?", (k,))
    return row["v"] if row else default

async def set_setting(k, v):
    await execute("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))

def parse_amt(s, avail):
    s = (s or "").lower().replace(",", "")
    if s == "all": return avail
    if s == "half": return avail // 2
    mul = 1
    if s.endswith("k"): mul, s = 1000, s[:-1]
    elif s.endswith("m"): mul, s = 10**6, s[:-1]
    try: v = int(float(s) * mul)
    except ValueError: return None
    return v if v > 0 else None

async def safe_edit(m, text, kb=None):
    try: await m.edit_text(text, reply_markup=kb)
    except TelegramBadRequest: pass

async def anim(m, frames, delay=0.55):
    for f in frames:
        await safe_edit(m, f)
        await asyncio.sleep(delay)

async def is_dead(msg, u):
    left = u["dead_until"] - now()
    if left > 0:
        await msg.reply(f"☠️ <b>Tum dead ho!</b>\nRevive hone me <b>{left // 60}m {left % 60}s</b> baaki.")
        return True
    return False

async def take_bet(msg, u, arg):
    """Validate + debit a bet. Returns amount or None."""
    if await is_dead(msg, u): return None
    if not arg:
        await msg.reply("💸 Amount batao!  Example: <code>100</code>, <code>5k</code>, <code>all</code>")
        return None
    w = await wallet(u["id"])
    amt = parse_amt(arg, w)
    if not amt: await msg.reply("❌ Invalid amount."); return None
    if amt > MAX_BET: await msg.reply(f"❌ Max bet {money(MAX_BET)}."); return None
    if not await debit(u["id"], amt):
        await msg.reply(f"❌ Itne paise nahi hain!  Wallet: <b>{money(w)}</b>"); return None
    return amt

async def reply_target(msg):
    rm = msg.reply_to_message
    if not rm or not rm.from_user or rm.from_user.is_bot or rm.from_user.id == msg.from_user.id:
        await msg.reply("↩️ Kisi dusre user ke message par <b>reply</b> karke command do.")
        return None
    return await get_user(rm.from_user)

# ───────────────────────── MIDDLEWARE ─────────────────────────
class Gate(BaseMiddleware):
    async def __call__(self, handler, event, data):
        tg = event.from_user
        if not tg or tg.is_bot:
            return await handler(event, data)
        u = await get_user(tg)
        chat = event.chat if isinstance(event, Message) else (event.message.chat if event.message else None)
        if chat and chat.type != ChatType.PRIVATE:
            await execute("INSERT OR REPLACE INTO chats(id,title) VALUES(?,?)", (chat.id, chat.title or ""))
        if not is_owner(tg):
            if u["banned"]:
                return
            if await setting("maint") == "1":
                if isinstance(event, Message):
                    await event.reply("🛠 <b>Bot maintenance me hai.</b> Thodi der baad aao.")
                else:
                    await event.answer("🛠 Maintenance", show_alert=True)
                return
        data["u"] = u
        return await handler(event, data)

# ───────────────────────── MENU / START ─────────────────────────
def home_text(name):
    return (f"<b>🎮 {BOT_NAME}</b>\n<i>@{BOT_USERNAME}</i>\n{SEP}\n"
            f"👋 Welcome, <b>{esc(name)}</b>\n\n"
            "⚔️ FIGHT   /kill  /rob  /duel\n"
            "💰 EARN    /daily  /bank\n"
            "🎮 PLAY    /games  /trade\n"
            "📈 MARKET  /market\n"
            "🛒 SHOP    /shop  /inventory\n"
            "🔮 SELL    /sellitem\n"
            f"{SEP}\n"
            "/profile → rank &amp; rival stats\n"
            "/register → ₹1,000 welcome bonus\n"
            "/daily → daily reward")

def main_kb():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="👨‍💻 DEVELOPER", url=f"https://t.me/{OWNER_USERNAME}"))
    b.row(InlineKeyboardButton(text="✨ SUPPORT", url=SUPPORT_URL),
          InlineKeyboardButton(text="📢 UPDATES", url=UPDATES_URL))
    b.row(InlineKeyboardButton(text="📚 HELP & COMMANDS", callback_data="menu:help"))
    b.row(InlineKeyboardButton(text="🎮 PLAY", callback_data="menu:play"),
          InlineKeyboardButton(text="👛 WALLET", callback_data="menu:wallet"))
    b.row(InlineKeyboardButton(text="📈 MARKET", callback_data="menu:market"),
          InlineKeyboardButton(text="🏦 BANK", callback_data="menu:bank"))
    b.row(InlineKeyboardButton(text="➕ ADD ME TO YOUR GROUP",
                               url=f"https://t.me/{BOT_USERNAME}?startgroup=true"))
    return b.as_markup()

def back_kb():
    b = InlineKeyboardBuilder()
    b.button(text="⬅️ Back", callback_data="menu:home")
    return b.as_markup()

HELP_TEXT = f"""<b>📚 COMMANDS</b>
{SEP}
<b>💰 Economy</b>
/daily /bal /bank /deposit /withdraw /pay /top /profile /register
<b>🎮 Games</b>
/slots 🎰  /dice 🎲  /bet 100 5  /trade 100  /mines 500
<b>⚔️ Fight</b>
/rob  /kill  /duel 500  (reply to user)
<b>📈 Market</b>
/market  /portfolio
<b>🛒 Shop</b>
/shop  /inventory  /sellitem
<b>🛡 Group Admin</b>
/ban /unban /kick /mute /unmute /warn /unwarn /pin /unpin /del /id
<i>Amount me k, m, all, half chalta hai (5k, 2m).</i>"""

PLAY_TEXT = f"""<b>🎮 PLAY HUB</b>
{SEP}
/trade 100 → UP/DOWN market guess
/mines 500 → 💎 dhundo, 💣 se bacho
/bet 100 5 → high risk dice (5x)
/slots 200 → 🎰 slot machine
/dice 100 → bot se dice battle
Reply + /duel 5000 → player vs player"""

@r.message(CommandStart())
async def start(msg: Message, u):
    m = await msg.answer(f"🎮 <b>Booting {BOT_NAME}…</b>")
    await anim(m, ["⬛⬛⬛⬛⬛ <b>0%</b>", "🟩⬛⬛⬛⬛ <b>25%</b>", "🟩🟩🟩⬛⬛ <b>60%</b>",
                   "🟩🟩🟩🟩⬛ <b>85%</b>", "🟩🟩🟩🟩🟩 <b>100%</b> ✅"], 0.35)
    await safe_edit(m, home_text(msg.from_user.full_name), main_kb())

@r.message(Command("help", "commands"))
async def help_cmd(msg: Message, u):
    await msg.answer(HELP_TEXT)

@r.callback_query(F.data.startswith("menu:"))
async def menu_cb(cb: CallbackQuery, u):
    page = cb.data.split(":")[1]
    if page == "home": await safe_edit(cb.message, home_text(cb.from_user.full_name), main_kb())
    elif page == "help": await safe_edit(cb.message, HELP_TEXT, back_kb())
    elif page == "play": await safe_edit(cb.message, PLAY_TEXT, back_kb())
    elif page == "wallet": await safe_edit(cb.message, wallet_text(u), back_kb())
    elif page == "bank": await safe_edit(cb.message, bank_text(u), bank_kb())
    elif page == "market": await safe_edit(cb.message, await market_text(), await market_kb())
    await cb.answer()

@r.message(Command("games"))
async def games_cmd(msg: Message, u):
    await msg.answer(PLAY_TEXT)

@r.message(Command("register"))
async def register(msg: Message, u):
    if u["registered"]:
        return await msg.reply("✅ Tum pehle se registered ho!")
    await execute("UPDATE users SET registered=1 WHERE id=?", (u["id"],))
    await add_money(u["id"], 1000)
    await msg.reply("🎉 <b>Registered!</b>\n🎁 Welcome bonus: <b>+₹1,000</b>\nAb saare commands unlock ✅")

# ───────────────────────── ECONOMY ─────────────────────────
@r.message(Command("daily"))
async def daily(msg: Message, u):
    t = now()
    gap = t - u["last_daily"]
    if gap < 86400:
        left = 86400 - gap
        return await msg.reply(f"⏳ <b>Daily already claimed!</b>\nAgla reward: <b>{left // 3600}h {left % 3600 // 60}m</b> me")
    streak = u["streak"] + 1 if gap < 172800 else 1
    reward = 1500 + min(streak, 10) * 100
    m = await msg.reply("🎁 <b>Opening daily box…</b>")
    await anim(m, ["📦", "🎁✨", "💫🎊💫", "🎉💰🎉"], 0.5)
    await execute("UPDATE users SET wallet=wallet+?, last_daily=?, streak=? WHERE id=?",
                  (reward, t, streak, u["id"]))
    bal = await wallet(u["id"])
    await safe_edit(m, f"🎁 <b>DAILY CLAIMED</b>\n{SEP}\nReward added\n\n"
                       f"💵 Reward: <b>+{money(reward)}</b>\n🔥 Streak: <b>{streak} day(s)</b>\n"
                       f"💰 Balance: <b>{money(bal)}</b>")

def wallet_text(u):
    return (f"👛 <b>WALLET</b>\n{SEP}\n💵 Cash: <b>{money(u['wallet'])}</b>\n"
            f"🏦 Bank: <b>{money(u['bank'])}</b>\n💎 Net: <b>{money(u['wallet'] + u['bank'])}</b>")

def bank_text(u):
    return (f"🏦 <b>BANK</b>\n{SEP}\nBank ke paise <b>/rob</b> se safe rehte hain 🔒\n\n"
            f"💵 Cash: <b>{money(u['wallet'])}</b>\n🏦 Saved: <b>{money(u['bank'])}</b>\n\n"
            "/deposit amt  •  /withdraw amt")

def bank_kb():
    b = InlineKeyboardBuilder()
    b.button(text="⬇️ Deposit ALL", callback_data="bk:dep")
    b.button(text="⬆️ Withdraw ALL", callback_data="bk:wd")
    b.button(text="⬅️ Back", callback_data="menu:home")
    b.adjust(2, 1)
    return b.as_markup()

@r.message(Command("bal", "balance", "wallet"))
async def bal_cmd(msg: Message, u):
    await msg.reply(wallet_text(u))

@r.message(Command("bank"))
async def bank_cmd(msg: Message, u):
    await msg.reply(bank_text(u), reply_markup=bank_kb())

@r.callback_query(F.data.startswith("bk:"))
async def bank_cb(cb: CallbackQuery, u):
    if cb.data == "bk:dep":
        await execute("UPDATE users SET bank=bank+wallet, wallet=0 WHERE id=?", (u["id"],))
    else:
        await execute("UPDATE users SET wallet=wallet+bank, bank=0 WHERE id=?", (u["id"],))
    u = await fetchone("SELECT * FROM users WHERE id=?", (u["id"],))
    await safe_edit(cb.message, bank_text(u), bank_kb())
    await cb.answer("✅ Done")

@r.message(Command("deposit", "dep"))
async def deposit(msg: Message, u, command: CommandObject):
    amt = parse_amt(command.args, u["wallet"])
    if not amt or amt > u["wallet"]: return await msg.reply("❌ Valid amount do (wallet se zyada nahi).")
    await execute("UPDATE users SET wallet=wallet-?, bank=bank+? WHERE id=?", (amt, amt, u["id"]))
    await msg.reply(f"🏦 Deposited <b>{money(amt)}</b> ✅")

@r.message(Command("withdraw", "wd"))
async def withdraw(msg: Message, u, command: CommandObject):
    amt = parse_amt(command.args, u["bank"])
    if not amt or amt > u["bank"]: return await msg.reply("❌ Valid amount do (bank se zyada nahi).")
    await execute("UPDATE users SET wallet=wallet+?, bank=bank-? WHERE id=?", (amt, amt, u["id"]))
    await msg.reply(f"💵 Withdrawn <b>{money(amt)}</b> ✅")

@r.message(Command("pay", "give"))
async def pay(msg: Message, u, command: CommandObject):
    tg = await reply_target(msg)
    if not tg: return
    amt = parse_amt(command.args, u["wallet"])
    if not amt: return await msg.reply("Usage: reply + <code>/pay 500</code>")
    if not await debit(u["id"], amt): return await msg.reply("❌ Itne paise nahi hain.")
    got = int(amt * 0.98)
    await add_money(tg["id"], got)
    await msg.reply(f"💸 {mention(u['id'], u['name'])} → {mention(tg['id'], tg['name'])}\n"
                    f"Sent <b>{money(got)}</b> (2% fee)")

@r.message(Command("top", "leaderboard", "lb"))
async def top(msg: Message, u):
    rows = await fetchall("SELECT id,name,title,wallet+bank AS nw FROM users WHERE banned=0 "
                          "ORDER BY nw DESC LIMIT 10")
    medals = ["🥇", "🥈", "🥉"] + ["🔹"] * 7
    lines = [f"{medals[i]} {esc(x['name'])} {esc(x['title'])} — <b>{money(x['nw'])}</b>" for i, x in enumerate(rows)]
    await msg.reply(f"🏆 <b>RICHEST PLAYERS</b>\n{SEP}\n" + "\n".join(lines))

async def net_worth(uid):
    u = await fetchone("SELECT wallet,bank FROM users WHERE id=?", (uid,))
    total = u["wallet"] + u["bank"]
    for h in await fetchall("SELECT h.sym,h.qty,p.price FROM holdings h JOIN prices p ON p.sym=h.sym WHERE h.uid=?", (uid,)):
        total += int(h["qty"] * h["price"])
    return total

@r.message(Command("profile", "me"))
async def profile(msg: Message, u):
    tg = u
    if msg.reply_to_message and msg.reply_to_message.from_user and not msg.reply_to_message.from_user.is_bot:
        tg = await get_user(msg.reply_to_message.from_user)
    nw = tg["wallet"] + tg["bank"]
    rank = (await fetchone("SELECT COUNT(*)+1 AS r FROM users WHERE wallet+bank>?", (nw,)))["r"]
    rival = await fetchone("SELECT name,wallet+bank AS nw FROM users WHERE wallet+bank>? AND id!=? "
                           "ORDER BY nw ASC LIMIT 1", (nw, tg["id"]))
    rv = f"{esc(rival['name'])} ({money(rival['nw'])})" if rival else "👑 Koi nahi — tum #1 ho!"
    status = "☠️ Dead" if tg["dead_until"] > now() else "❤️ Alive"
    await msg.reply(
        f"👤 <b>{esc(tg['name'])}</b> {esc(tg['title'])}\n{SEP}\n"
        f"🏅 Rank: <b>#{rank}</b>   {status}\n💰 Cash: <b>{money(tg['wallet'])}</b>\n"
        f"🏦 Bank: <b>{money(tg['bank'])}</b>\n💎 Net worth: <b>{money(await net_worth(tg['id']))}</b>\n"
        f"🔥 Streak: <b>{tg['streak']}</b>\n☠️ Kills: <b>{tg['kills']}</b>\n"
        f"🏆 W/L: <b>{tg['wins']}/{tg['losses']}</b>\n⚔️ Rival: {rv}")

# ───────────────────────── GAMES ─────────────────────────
@r.message(Command("slots", "slot"))
async def slots(msg: Message, u, command: CommandObject):
    amt = await take_bet(msg, u, command.args)
    if not amt: return
    d = await msg.answer_dice(emoji="🎰")
    await asyncio.sleep(3.6)
    v = d.dice.value - 1
    reels = [v % 4, (v // 4) % 4, v // 16]   # 0 BAR, 1 grape, 2 lemon, 3 seven
    if reels[0] == reels[1] == reels[2]:
        mult = 10 if reels[0] == 3 else 5
    elif len(set(reels)) == 2:
        mult = 1   # two matching = push
    else:
        mult = 0
    win = int(amt * mult)
    if win: await add_money(u["id"], win)
    if mult > 1: await record(u["id"], True)
    elif mult == 0: await record(u["id"], False)
    txt = {10: f"🎰 <b>JACKPOT 777!!</b> 🎉 +{money(win - amt)}", 5: f"🎰 <b>Triple match!</b> 🔥 +{money(win - amt)}",
           1: "🎰 Two match — bet wapas ↩️", 0: f"🎰 Haar gaye… -{money(amt)} 💔"}[mult]
    await msg.reply(f"{txt}\n💰 Balance: <b>{money(await wallet(u['id']))}</b>")

@r.message(Command("dice"))
async def dice(msg: Message, u, command: CommandObject):
    amt = await take_bet(msg, u, command.args)
    if not amt: return
    me = await msg.answer_dice(emoji="🎲")
    await asyncio.sleep(0.8)
    botd = await msg.answer_dice(emoji="🎲")
    await asyncio.sleep(3.5)
    a, b = me.dice.value, botd.dice.value
    if a > b:
        await add_money(u["id"], amt * 2); await record(u["id"], True)
        t = f"🎲 <b>{a} vs {b}</b> — Jeet gaye! 🎉 +{money(amt)}"
    elif a < b:
        await record(u["id"], False); t = f"🎲 <b>{a} vs {b}</b> — Bot jeet gaya 💔 -{money(amt)}"
    else:
        await add_money(u["id"], amt); t = f"🎲 <b>{a} vs {b}</b> — Tie, bet wapas ↩️"
    await msg.reply(f"{t}\n💰 Balance: <b>{money(await wallet(u['id']))}</b>")

@r.message(Command("bet"))
async def bet(msg: Message, u, command: CommandObject):
    parts = (command.args or "").split()
    if len(parts) < 2: return await msg.reply("Usage: <code>/bet 100 5</code>  (amount, multiplier 1.5–50)")
    try: mult = float(parts[1].lower().rstrip("x"))
    except ValueError: return await msg.reply("❌ Multiplier number hona chahiye.")
    if not 1.5 <= mult <= 50: return await msg.reply("❌ Multiplier 1.5 se 50 ke beech rakho.")
    amt = await take_bet(msg, u, parts[0])
    if not amt: return
    m = await msg.reply(f"🎲 <b>High-risk dice</b> • {mult}x\n")
    await anim(m, ["🎲 Rolling.", "🎲 Rolling..", "🎲 Rolling..."], 0.55)
    roll = random.random()
    chance = 0.95 / mult
    if roll < chance:
        win = int(amt * mult); await add_money(u["id"], win); await record(u["id"], True)
        t = f"✅ <b>WIN!</b> 🎉\nPayout: <b>{money(win)}</b> ({mult}x)"
    else:
        await record(u["id"], False); t = f"❌ <b>LOSE</b> 💔\n-{money(amt)}"
    await safe_edit(m, f"{t}\n🎯 Chance tha: {chance * 100:.1f}%\n💰 Balance: <b>{money(await wallet(u['id']))}</b>")

# ---- /trade : UP / DOWN ----
@r.message(Command("trade"))
async def trade(msg: Message, u, command: CommandObject):
    if await is_dead(msg, u): return
    w = await wallet(u["id"]); amt = parse_amt(command.args, w)
    if not amt or amt > w or amt > MAX_BET:
        return await msg.reply("Usage: <code>/trade 100</code> — paise wallet me hone chahiye.")
    b = InlineKeyboardBuilder()
    b.button(text="📈 UP", callback_data=f"tr:{u['id']}:{amt}:u")
    b.button(text="📉 DOWN", callback_data=f"tr:{u['id']}:{amt}:d")
    await msg.reply(f"📊 <b>QUICK TRADE</b>\n{SEP}\nBet: <b>{money(amt)}</b>  •  Payout: <b>1.9x</b>\n"
                    "Market upar jayega ya neeche?", reply_markup=b.as_markup())

@r.callback_query(F.data.startswith("tr:"))
async def trade_cb(cb: CallbackQuery, u):
    _, uid, amt, side = cb.data.split(":")
    if cb.from_user.id != int(uid): return await cb.answer("Ye tumhara trade nahi hai!", show_alert=True)
    amt = int(amt)
    if u["dead_until"] > now(): return await cb.answer("☠️ Tum dead ho!", show_alert=True)
    if not await debit(u["id"], amt): return await cb.answer("❌ Paise kam hain!", show_alert=True)
    await cb.answer()
    m = cb.message
    await anim(m, ["📊 <b>Market moving…</b>\n▁▂▃", "📊 <b>Market moving…</b>\n▃▅▂▆", "📊 <b>Market moving…</b>\n▂▇▃▅▁▆"], 0.6)
    win = random.random() < 0.48
    move = random.uniform(0.2, 3.5) * (1 if (side == "u") == win else -1)
    arrow = "📈" if move > 0 else "📉"
    if win:
        await add_money(u["id"], int(amt * 1.9)); await record(u["id"], True)
        t = f"✅ <b>PROFIT!</b> +{money(int(amt * 0.9))}"
    else:
        await record(u["id"], False); t = f"❌ <b>LOSS</b> -{money(amt)}"
    await safe_edit(m, f"{arrow} Market {move:+.2f}%\n{t}\n💰 Balance: <b>{money(await wallet(u['id']))}</b>")

# ---- /mines ----
MINES: dict = {}

def mines_mult(safe, mines=5):
    mult = 1.0
    for i in range(safe): mult *= (25 - i) / (25 - mines - i)
    return round(mult * 0.97, 2)

def mines_kb(g, reveal=False):
    b = InlineKeyboardBuilder()
    for i in range(25):
        if i in g["open"]: t = "💎"
        elif reveal: t = "💣" if i in g["mines"] else "▫️"
        else: t = "⬜"
        b.button(text=t, callback_data=f"mn:{i}")
    b.adjust(5)
    if not reveal and g["open"]:
        b.row(InlineKeyboardButton(text=f"💰 Cashout {money(int(g['bet'] * mines_mult(len(g['open']))))}",
                                   callback_data="mn:cash"))
    return b.as_markup()

@r.message(Command("mines"))
async def mines_cmd(msg: Message, u, command: CommandObject):
    amt = await take_bet(msg, u, command.args)
    if not amt: return
    g = {"uid": u["id"], "bet": amt, "mines": set(random.sample(range(25), 5)), "open": set()}
    m = await msg.reply(f"💣 <b>MINES</b> • 5 bombs • Bet {money(amt)}\n💎 Tile kholo, cashout karo!")
    MINES[(m.chat.id, m.message_id)] = g
    await safe_edit(m, f"💣 <b>MINES</b> • 5 bombs • Bet {money(amt)}\nNext: <b>{mines_mult(1)}x</b>", mines_kb(g))

async def mines_end(cb, g, win, reveal_txt):
    MINES.pop((cb.message.chat.id, cb.message.message_id), None)
    await record(g["uid"], win)
    await safe_edit(cb.message, reveal_txt + f"\n💰 Balance: <b>{money(await wallet(g['uid']))}</b>", mines_kb(g, True))

@r.callback_query(F.data.startswith("mn:"))
async def mines_cb(cb: CallbackQuery, u):
    g = MINES.get((cb.message.chat.id, cb.message.message_id))
    if not g: return await cb.answer("Game expire ho gaya.", show_alert=True)
    if cb.from_user.id != g["uid"]: return await cb.answer("Ye tumhara game nahi hai!", show_alert=True)
    act = cb.data.split(":")[1]
    if act == "cash":
        win = int(g["bet"] * mines_mult(len(g["open"])))
        await add_money(g["uid"], win)
        await mines_end(cb, g, True, f"💰 <b>CASHED OUT!</b> {money(win)} ({mines_mult(len(g['open']))}x) 🎉")
        return await cb.answer("Cashed out!")
    i = int(act)
    if i in g["open"]: return await cb.answer()
    if i in g["mines"]:
        g["open"].add(i)
        await mines_end(cb, g, False, f"💥 <b>BOOM!</b> Bomb mil gaya… -{money(g['bet'])}")
        return await cb.answer("💥 BOOM!")
    g["open"].add(i)
    if len(g["open"]) == 20:
        win = int(g["bet"] * mines_mult(20)); await add_money(g["uid"], win)
        await mines_end(cb, g, True, f"👑 <b>PERFECT!</b> Sab safe tiles! {money(win)}")
        return await cb.answer("PERFECT!")
    n = len(g["open"])
    await safe_edit(cb.message, f"💣 <b>MINES</b> • Bet {money(g['bet'])}\n💎 {n} safe • Now <b>{mines_mult(n)}x</b> • Next <b>{mines_mult(n + 1)}x</b>", mines_kb(g))
    await cb.answer("💎 Safe!")

# ───────────────────────── FIGHT ─────────────────────────
@r.message(Command("rob"))
async def rob(msg: Message, u):
    if await is_dead(msg, u): return
    tg = await reply_target(msg)
    if not tg: return
    wait = 600 - (now() - u["last_rob"])
    if wait > 0: return await msg.reply(f"⏳ Police alert! <b>{wait // 60}m {wait % 60}s</b> baad try karo.")
    if tg["dead_until"] > now(): return await msg.reply("☠️ Wo already dead hai.")
    if tg["wallet"] < 200: return await msg.reply("🪙 Uski jeb khaali hai (bank me rakhta hoga 😏).")
    await execute("UPDATE users SET last_rob=? WHERE id=?", (now(), u["id"]))
    m = await msg.reply("🕵️ <b>Sneaking in…</b>")
    await anim(m, ["🕵️ Sneaking in…", "🔓 Picking pocket…", "🏃 Running…"], 0.7)
    if random.random() < 0.45:
        loot = int(tg["wallet"] * random.uniform(0.10, 0.30))
        if await debit(tg["id"], loot):
            await add_money(u["id"], loot)
            return await safe_edit(m, f"💰 <b>ROBBERY SUCCESS!</b>\n{mention(u['id'], u['name'])} ne {mention(tg['id'], tg['name'])} se <b>{money(loot)}</b> chura liye! 😈")
    fine = min(await wallet(u["id"]), max(100, int(u["wallet"] * 0.10)))
    if await debit(u["id"], fine): await add_money(tg["id"], fine)
    await safe_edit(m, f"🚨 <b>PAKDE GAYE!</b>\nFine <b>{money(fine)}</b> {mention(tg['id'], tg['name'])} ko mila 👮")

@r.message(Command("kill"))
async def kill(msg: Message, u):
    if await is_dead(msg, u): return
    tg = await reply_target(msg)
    if not tg: return
    wait = 300 - (now() - u["last_kill"])
    if wait > 0: return await msg.reply(f"⏳ Reload ho raha hai… <b>{wait // 60}m {wait % 60}s</b>")
    if tg["dead_until"] > now(): return await msg.reply("☠️ Wo already dead hai.")
    await execute("UPDATE users SET last_kill=? WHERE id=?", (now(), u["id"]))
    m = await msg.reply("🔫 <b>Aiming…</b>")
    await anim(m, ["🎯 Aiming…", "🔫 Bang!", "💥💥💥"], 0.7)
    if random.random() < 0.60:
        bounty = int(tg["wallet"] * 0.05)
        if bounty and await debit(tg["id"], bounty): await add_money(u["id"], bounty)
        await execute("UPDATE users SET dead_until=? WHERE id=?", (now() + 300, tg["id"]))
        await execute("UPDATE users SET kills=kills+1 WHERE id=?", (u["id"],))
        await safe_edit(m, f"☠️ <b>KILLED!</b>\n{mention(u['id'], u['name'])} ne {mention(tg['id'], tg['name'])} ko maar diya!\n💰 Bounty: <b>{money(bounty)}</b> • 5 min dead")
    else:
        await execute("UPDATE users SET dead_until=? WHERE id=?", (now() + 120, u["id"]))
        await safe_edit(m, f"🩸 <b>MISS!</b> {mention(tg['id'], tg['name'])} ne counter kiya!\nTum 2 min ke liye dead 💀")

@r.message(Command("duel"))
async def duel(msg: Message, u, command: CommandObject):
    if await is_dead(msg, u): return
    tg = await reply_target(msg)
    if not tg: return
    amt = parse_amt(command.args, u["wallet"])
    if not amt or amt > u["wallet"] or amt > MAX_BET:
        return await msg.reply("Usage: reply + <code>/duel 500</code>")
    b = InlineKeyboardBuilder()
    b.button(text="⚔️ Accept", callback_data=f"du:{u['id']}:{tg['id']}:{amt}:y")
    b.button(text="🏳️ Decline", callback_data=f"du:{u['id']}:{tg['id']}:{amt}:n")
    await msg.reply(f"⚔️ <b>DUEL CHALLENGE</b>\n{SEP}\n{mention(u['id'], u['name'])} vs {mention(tg['id'], tg['name'])}\n"
                    f"💰 Stake: <b>{money(amt)}</b> each", reply_markup=b.as_markup())

@r.callback_query(F.data.startswith("du:"))
async def duel_cb(cb: CallbackQuery, u):
    _, a, b_, amt, ans = cb.data.split(":"); a, b_, amt = int(a), int(b_), int(amt)
    if cb.from_user.id != b_: return await cb.answer("Ye challenge tumhare liye nahi hai!", show_alert=True)
    if ans == "n":
        await safe_edit(cb.message, "🏳️ <b>Duel declined.</b>"); return await cb.answer()
    if not await debit(a, amt): return await safe_edit(cb.message, "❌ Challenger ke paas paise nahi bache.")
    if not await debit(b_, amt):
        await add_money(a, amt); return await cb.answer("❌ Tumhare paas paise kam hain!", show_alert=True)
    await cb.answer()
    A = await fetchone("SELECT * FROM users WHERE id=?", (a,)); B = await fetchone("SELECT * FROM users WHERE id=?", (b_,))
    await anim(cb.message, ["⚔️ <b>DUEL START</b>", "🗡️ ⚔️ 🛡️", "💥 ⚔️ 💥", "🔥 Deciding… 🔥"], 0.7)
    win, lose = (A, B) if random.random() < 0.5 else (B, A)
    prize = int(amt * 2 * 0.95)
    await add_money(win["id"], prize); await record(win["id"], True); await record(lose["id"], False)
    await safe_edit(cb.message, f"🏆 <b>{esc(win['name'])} WINS!</b>\n{SEP}\n"
                                f"💰 Prize: <b>{money(prize)}</b> (5% fee)\n💔 {esc(lose['name'])} lost {money(amt)}")

# ───────────────────────── MARKET ─────────────────────────
async def market_text():
    rows = {x["sym"]: x for x in await fetchall("SELECT * FROM prices")}
    lines = []
    for sym, (emo, name, _) in STOCKS.items():
        p = rows[sym]; ch = (p["price"] - p["prev"]) / p["prev"] * 100 if p["prev"] else 0
        lines.append(f"{emo} <b>{sym}</b> • {name}\n    {money(p['price'])}  {'📈' if ch >= 0 else '📉'} {ch:+.2f}%")
    return (f"📈 <b>LIVE MARKET</b>\n{SEP}\n" + "\n".join(lines) +
            f"\n{SEP}\nCap: 500 shares each • Fee: {FEE * 100:.1f}% buy/sell\n🔄 Auto update: {MARKET_MINUTES} min")

async def market_kb():
    b = InlineKeyboardBuilder()
    for sym in STOCKS:
        b.button(text=f"🟢 {sym} ×1", callback_data=f"mk:b:{sym}:1")
        b.button(text=f"🟢 ×10", callback_data=f"mk:b:{sym}:10")
        b.button(text=f"🔴 {sym} ×1", callback_data=f"mk:s:{sym}:1")
        b.button(text=f"🔴 ×10", callback_data=f"mk:s:{sym}:10")
    b.button(text="🔄 Refresh", callback_data="mk:r:x:0")
    b.button(text="💼 Portfolio", callback_data="mk:p:x:0")
    b.button(text="❌ Close", callback_data="mk:c:x:0")
    b.adjust(*([4] * len(STOCKS)), 3)
    return b.as_markup()

@r.message(Command("market"))
async def market_cmd(msg: Message, u):
    await msg.reply(await market_text(), reply_markup=await market_kb())

async def portfolio_text(uid):
    rows = await fetchall("SELECT h.sym,h.qty,p.price FROM holdings h JOIN prices p ON p.sym=h.sym WHERE h.uid=? AND h.qty>0", (uid,))
    if not rows: return "💼 <b>PORTFOLIO</b>\nKhaali hai. /market se shares kharido!"
    total, lines = 0, []
    for x in rows:
        val = int(x["qty"] * x["price"]); total += val
        lines.append(f"{STOCKS[x['sym']][0]} <b>{x['sym']}</b> × {x['qty']} = {money(val)}")
    return f"💼 <b>PORTFOLIO</b>\n{SEP}\n" + "\n".join(lines) + f"\n{SEP}\n💎 Total: <b>{money(total)}</b>"

@r.message(Command("portfolio", "pf"))
async def portfolio_cmd(msg: Message, u):
    await msg.reply(await portfolio_text(u["id"]))

@r.callback_query(F.data.startswith("mk:"))
async def market_cb(cb: CallbackQuery, u):
    _, act, sym, n = cb.data.split(":"); n = int(n)
    if act == "c": await cb.message.delete(); return await cb.answer()
    if act == "p": await cb.answer(); return await cb.message.answer(await portfolio_text(u["id"]))
    note = "🔄 Updated"
    if act in ("b", "s"):
        price = (await fetchone("SELECT price FROM prices WHERE sym=?", (sym,)))["price"]
        held = await fetchone("SELECT qty FROM holdings WHERE uid=? AND sym=?", (u["id"], sym))
        qty = held["qty"] if held else 0
        if act == "b":
            cost = int(price * n * (1 + FEE))
            if qty + n > 500: note = "❌ Max 500 shares"
            elif not await debit(u["id"], cost): note = "❌ Paise kam hain"
            else:
                await execute("INSERT INTO holdings(uid,sym,qty) VALUES(?,?,?) ON CONFLICT(uid,sym) DO UPDATE SET qty=qty+?", (u["id"], sym, n, n))
                note = f"✅ Bought {n} {sym} for {money(cost)}"
        else:
            if qty < n: note = f"❌ Tumhare paas {qty} shares hain"
            else:
                gain = int(price * n * (1 - FEE))
                await execute("UPDATE holdings SET qty=qty-? WHERE uid=? AND sym=?", (n, u["id"], sym))
                await add_money(u["id"], gain)
                note = f"✅ Sold {n} {sym} for {money(gain)}"
    await safe_edit(cb.message, await market_text(), await market_kb())
    await cb.answer(note, show_alert=note.startswith("❌"))

async def market_loop():
    while True:
        await asyncio.sleep(MARKET_MINUTES * 60)
        try:
            for x in await fetchall("SELECT * FROM prices"):
                ch = max(-0.05, min(0.05, random.gauss(0, 0.02)))
                newp = max(x["base"] * 0.5, min(x["base"] * 2, x["price"] * (1 + ch)))
                await execute("UPDATE prices SET prev=?, price=? WHERE sym=?", (x["price"], round(newp, 2), x["sym"]))
        except Exception:
            logging.exception("market update failed")

# ───────────────────────── SHOP ─────────────────────────
@r.message(Command("shop"))
async def shop(msg: Message, u):
    b = InlineKeyboardBuilder()
    txt = f"🛒 <b>SHOP</b>\n{SEP}\n<b>🏷 Titles</b>\n"
    for k, (n, p) in TITLES.items():
        txt += f"{n} — {money(p)}\n"; b.button(text=f"{n} {money(p)}", callback_data=f"sh:t:{k}")
    txt += "\n<b>💎 Flex items</b>\n"
    for k, (n, p) in FLEX.items():
        txt += f"{n} — {money(p)}\n"; b.button(text=f"{n} {money(p)}", callback_data=f"sh:f:{k}")
    b.adjust(2)
    await msg.reply(txt, reply_markup=b.as_markup())

@r.callback_query(F.data.startswith("sh:"))
async def shop_cb(cb: CallbackQuery, u):
    _, kind, key = cb.data.split(":")
    label, price = (TITLES if kind == "t" else FLEX)[key]
    if not await debit(u["id"], price): return await cb.answer("❌ Paise kam hain!", show_alert=True)
    if kind == "t":
        await execute("UPDATE users SET title=? WHERE id=?", (label, u["id"]))
    await execute("INSERT INTO items(uid,item,qty) VALUES(?,?,1) ON CONFLICT(uid,item) DO UPDATE SET qty=qty+1", (u["id"], f"{kind}:{key}"))
    await cb.answer(f"✅ Bought {label}!", show_alert=True)

def item_label(code):
    kind, key = code.split(":")
    return (TITLES if kind == "t" else FLEX)[key]

@r.message(Command("inventory", "inv"))
async def inventory(msg: Message, u):
    rows = await fetchall("SELECT item,qty FROM items WHERE uid=? AND qty>0", (u["id"],))
    if not rows: return await msg.reply("🎒 Inventory khaali hai. /shop dekho!")
    await msg.reply(f"🎒 <b>INVENTORY</b>\n{SEP}\n" + "\n".join(f"{item_label(x['item'])[0]} × {x['qty']}" for x in rows))

@r.message(Command("sellitem"))
async def sellitem(msg: Message, u):
    rows = await fetchall("SELECT item,qty FROM items WHERE uid=? AND qty>0", (u["id"],))
    if not rows: return await msg.reply("🎒 Bechne ke liye kuch nahi hai.")
    b = InlineKeyboardBuilder()
    for x in rows:
        n, p = item_label(x["item"]); b.button(text=f"{n} → {money(int(p * 0.7))}", callback_data=f"sl:{x['item']}")
    b.adjust(1)
    await msg.reply("🔮 <b>SELL ITEM</b> (70% value milegi)", reply_markup=b.as_markup())

@r.callback_query(F.data.startswith("sl:"))
async def sell_cb(cb: CallbackQuery, u):
    code = cb.data[3:]
    cur = await execute("UPDATE items SET qty=qty-1 WHERE uid=? AND item=? AND qty>0", (u["id"], code))
    if cur.rowcount != 1: return await cb.answer("Item nahi mila.", show_alert=True)
    n, p = item_label(code); await add_money(u["id"], int(p * 0.7))
    if code.startswith("t:") and u["title"] == n:
        await execute("UPDATE users SET title='' WHERE id=?", (u["id"],))
    await cb.answer(f"✅ Sold {n} for {money(int(p * 0.7))}", show_alert=True)

# ───────────────────────── GROUP ADMIN ─────────────────────────
async def is_chat_admin(chat_id, uid):
    try:
        mem = await bot.get_chat_member(chat_id, uid)
        return mem.status in ("administrator", "creator")
    except Exception:
        return False

async def mod_ok(msg: Message):
    if msg.chat.type == ChatType.PRIVATE:
        await msg.reply("👥 Ye command sirf group me chalta hai."); return False
    if is_owner(msg.from_user) or await is_chat_admin(msg.chat.id, msg.from_user.id): return True
    await msg.reply("🚫 Sirf group admins ye command use kar sakte hain."); return False

async def find_target(msg: Message, command: CommandObject):
    args = (command.args or "").split()
    rm = msg.reply_to_message
    if rm and rm.from_user: return rm.from_user.id, rm.from_user.full_name, args
    if args:
        a = args[0]; row = None
        if a.lstrip("-").isdigit():
            row = await fetchone("SELECT id,name FROM users WHERE id=?", (int(a),))
            if not row: return int(a), a, args[1:]
        elif a.startswith("@"):
            row = await fetchone("SELECT id,name FROM users WHERE username=?", (a[1:].lower(),))
        if row: return row["id"], row["name"], args[1:]
    return None, None, args

async def pick(msg, command, protect=True):
    uid, name, rest = await find_target(msg, command)
    if not uid:
        await msg.reply("↩️ User ko <b>reply</b> karo ya <code>@username</code>/ID do."); return None
    if protect and (uid == bot.id or await is_chat_admin(msg.chat.id, uid)):
        await msg.reply("🛡 Admin/bot par ye action nahi ho sakta."); return None
    return uid, name, rest

def parse_dur(s):
    m = re.fullmatch(r"(\d+)([smhd]?)", s or "")
    return int(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "": 60}[m.group(2)] if m else None

FULL = ChatPermissions(can_send_messages=True, can_send_audios=True, can_send_documents=True,
                       can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
                       can_send_voice_notes=True, can_send_polls=True, can_send_other_messages=True,
                       can_add_web_page_previews=True)

async def mod_action(msg, coro, ok_text):
    try:
        await coro; await msg.reply(ok_text)
    except Exception as e:
        await msg.reply(f"❌ Fail: <code>{esc(e)}</code>\nBot ko group me <b>admin</b> banao (ban/restrict rights ke saath).")

@r.message(Command("ban"))
async def ban(msg: Message, u, command: CommandObject):
    if not await mod_ok(msg): return
    t = await pick(msg, command)
    if t: await mod_action(msg, bot.ban_chat_member(msg.chat.id, t[0]), f"🔨 <b>{esc(t[1])}</b> banned!  {esc(' '.join(t[2]))}")

@r.message(Command("unban"))
async def unban(msg: Message, u, command: CommandObject):
    if not await mod_ok(msg): return
    t = await pick(msg, command, protect=False)
    if t: await mod_action(msg, bot.unban_chat_member(msg.chat.id, t[0], only_if_banned=True), f"✅ <b>{esc(t[1])}</b> unbanned.")

@r.message(Command("kick"))
async def kick(msg: Message, u, command: CommandObject):
    if not await mod_ok(msg): return
    t = await pick(msg, command)
    if not t: return
    async def _k():
        await bot.ban_chat_member(msg.chat.id, t[0]); await bot.unban_chat_member(msg.chat.id, t[0])
    await mod_action(msg, _k(), f"👢 <b>{esc(t[1])}</b> kicked!")

@r.message(Command("mute"))
async def mute(msg: Message, u, command: CommandObject):
    if not await mod_ok(msg): return
    t = await pick(msg, command)
    if not t: return
    secs = parse_dur(t[2][0]) if t[2] else None
    until = datetime.now() + timedelta(seconds=secs) if secs else None
    label = f"{secs // 60} min" if secs else "forever"
    await mod_action(msg, bot.restrict_chat_member(msg.chat.id, t[0], ChatPermissions(can_send_messages=False), until_date=until),
                     f"🔇 <b>{esc(t[1])}</b> muted ({label}).\n<i>Tip: /mute 10m, 2h, 1d</i>")

@r.message(Command("unmute"))
async def unmute(msg: Message, u, command: CommandObject):
    if not await mod_ok(msg): return
    t = await pick(msg, command, protect=False)
    if t: await mod_action(msg, bot.restrict_chat_member(msg.chat.id, t[0], FULL), f"🔊 <b>{esc(t[1])}</b> unmuted.")

@r.message(Command("warn"))
async def warn(msg: Message, u, command: CommandObject):
    if not await mod_ok(msg): return
    t = await pick(msg, command)
    if not t: return
    await execute("INSERT INTO warns(chat,uid,n) VALUES(?,?,1) ON CONFLICT(chat,uid) DO UPDATE SET n=n+1", (msg.chat.id, t[0]))
    n = (await fetchone("SELECT n FROM warns WHERE chat=? AND uid=?", (msg.chat.id, t[0])))["n"]
    if n >= 3:
        await execute("DELETE FROM warns WHERE chat=? AND uid=?", (msg.chat.id, t[0]))
        await mod_action(msg, bot.ban_chat_member(msg.chat.id, t[0]), f"⛔ <b>{esc(t[1])}</b> ko 3/3 warns → banned!")
    else:
        await msg.reply(f"⚠️ <b>{esc(t[1])}</b> warned ({n}/3). {esc(' '.join(t[2]))}")

@r.message(Command("unwarn"))
async def unwarn(msg: Message, u, command: CommandObject):
    if not await mod_ok(msg): return
    t = await pick(msg, command, protect=False)
    if t:
        await execute("DELETE FROM warns WHERE chat=? AND uid=?", (msg.chat.id, t[0]))
        await msg.reply(f"✅ <b>{esc(t[1])}</b> ke warns clear.")

@r.message(Command("pin"))
async def pin(msg: Message, u):
    if not await mod_ok(msg): return
    if not msg.reply_to_message: return await msg.reply("↩️ Pin karne wale message par reply karo.")
    await mod_action(msg, bot.pin_chat_message(msg.chat.id, msg.reply_to_message.message_id), "📌 Pinned!")

@r.message(Command("unpin"))
async def unpin(msg: Message, u):
    if not await mod_ok(msg): return
    await mod_action(msg, bot.unpin_chat_message(msg.chat.id, msg.reply_to_message.message_id if msg.reply_to_message else None), "📌 Unpinned!")

@r.message(Command("del"))
async def delete_cmd(msg: Message, u):
    if not await mod_ok(msg): return
    if not msg.reply_to_message: return await msg.reply("↩️ Delete karne wale message par reply karo.")
    try:
        await msg.reply_to_message.delete(); await msg.delete()
    except Exception as e:
        await msg.reply(f"❌ <code>{esc(e)}</code>")

@r.message(Command("id"))
async def id_cmd(msg: Message, u):
    tg = msg.reply_to_message.from_user if msg.reply_to_message and msg.reply_to_message.from_user else msg.from_user
    await msg.reply(f"🆔 User: <code>{tg.id}</code>\n💬 Chat: <code>{msg.chat.id}</code>")

# ───────────────────────── OWNER ADMIN PANEL ─────────────────────────
def owner_only(fn):
    import inspect
    params = set(inspect.signature(fn).parameters)
    async def wrapper(msg: Message, **kw):
        if not is_owner(msg.from_user):
            return await msg.reply("🚫 Ye command sirf bot owner ke liye hai.")
        return await fn(msg, **{k: v for k, v in kw.items() if k in params})
    wrapper.__name__ = fn.__name__
    return wrapper

async def stats_text():
    users = (await fetchone("SELECT COUNT(*) c, COALESCE(SUM(wallet+bank),0) s FROM users"))
    banned = (await fetchone("SELECT COUNT(*) c FROM users WHERE banned=1"))["c"]
    chats = (await fetchone("SELECT COUNT(*) c FROM chats"))["c"]
    maint = "ON 🛠" if await setting("maint") == "1" else "OFF ✅"
    return (f"📊 <b>BOT STATS</b>\n{SEP}\n👥 Users: <b>{users['c']}</b>\n💬 Groups: <b>{chats}</b>\n"
            f"🚫 Bot-banned: <b>{banned}</b>\n💰 Money in economy: <b>{money(users['s'])}</b>\n🛠 Maintenance: <b>{maint}</b>")

def panel_kb():
    b = InlineKeyboardBuilder()
    b.button(text="📊 Stats", callback_data="ad:stats"); b.button(text="🏆 Top 10", callback_data="ad:top")
    b.button(text="🚫 Banned list", callback_data="ad:banned"); b.button(text="🛠 Toggle Maintenance", callback_data="ad:maint")
    b.button(text="📣 Broadcast help", callback_data="ad:bc"); b.button(text="📜 Owner commands", callback_data="ad:cmds")
    b.button(text="❌ Close", callback_data="ad:close")
    b.adjust(2, 2, 2, 1)
    return b.as_markup()

OWNER_CMDS = (f"<b>👑 OWNER COMMANDS</b>\n{SEP}\n/admin — panel\n/stats\n/gban (reply/@user/id) — bot se ban\n/ungban\n"
              "/addmoney (reply/@user) 5000\n/takemoney (reply/@user) 5000\n/setbal (reply/@user) 100000\n"
              "/broadcast text — sab users + groups\n/maint on|off\n/revive (reply)\n\n"
              "Group me /ban /kick /mute /warn… owner har group me bina admin bane chala sakta hai.")

@r.message(Command("admin", "panel"))
@owner_only
async def admin_panel(msg: Message, u):
    await msg.reply("👑 <b>ADMIN PANEL</b> — @" + OWNER_USERNAME + "\n" + await stats_text(), reply_markup=panel_kb())

@r.callback_query(F.data.startswith("ad:"))
async def admin_cb(cb: CallbackQuery, u):
    if not is_owner(cb.from_user): return await cb.answer("🚫 Owner only!", show_alert=True)
    act = cb.data[3:]
    if act == "close": await cb.message.delete(); return await cb.answer()
    if act == "stats": txt = await stats_text()
    elif act == "top":
        rows = await fetchall("SELECT name,wallet+bank nw FROM users ORDER BY nw DESC LIMIT 10")
        txt = "🏆 <b>TOP 10</b>\n" + "\n".join(f"{i + 1}. {esc(x['name'])} — {money(x['nw'])}" for i, x in enumerate(rows))
    elif act == "banned":
        rows = await fetchall("SELECT id,name FROM users WHERE banned=1 LIMIT 40")
        txt = "🚫 <b>BANNED</b>\n" + ("\n".join(f"• {esc(x['name'])} <code>{x['id']}</code>" for x in rows) or "Koi nahi.")
    elif act == "maint":
        new = "0" if await setting("maint") == "1" else "1"; await set_setting("maint", new); txt = await stats_text()
    elif act == "bc": txt = "📣 Use: <code>/broadcast your message</code>"
    else: txt = OWNER_CMDS
    await safe_edit(cb.message, txt, panel_kb()); await cb.answer()

@r.message(Command("stats"))
@owner_only
async def stats_cmd(msg: Message, u): await msg.reply(await stats_text())

@r.message(Command("maint"))
@owner_only
async def maint_cmd(msg: Message, u, command: CommandObject):
    on = (command.args or "").strip().lower() == "on"
    await set_setting("maint", "1" if on else "0"); await msg.reply(f"🛠 Maintenance: <b>{'ON' if on else 'OFF'}</b>")

@r.message(Command("gban"))
@owner_only
async def gban(msg: Message, u, command: CommandObject):
    uid, name, _ = await find_target(msg, command)
    if not uid: return await msg.reply("Reply / @user / ID do.")
    await execute("UPDATE users SET banned=1 WHERE id=?", (uid,)); await msg.reply(f"🚫 <b>{esc(name)}</b> bot se ban.")

@r.message(Command("ungban"))
@owner_only
async def ungban(msg: Message, u, command: CommandObject):
    uid, name, _ = await find_target(msg, command)
    if not uid: return await msg.reply("Reply / @user / ID do.")
    await execute("UPDATE users SET banned=0 WHERE id=?", (uid,)); await msg.reply(f"✅ <b>{esc(name)}</b> unbanned (bot).")

async def money_cmd(msg, command, mode):
    uid, name, rest = await find_target(msg, command)
    amt = parse_amt(rest[0], 10**12) if rest else None
    if not uid or not amt: return await msg.reply("Usage: reply/@user + amount")
    row = await fetchone("SELECT id FROM users WHERE id=?", (uid,))
    if not row: return await msg.reply("❌ User database me nahi hai.")
    if mode == "add": await add_money(uid, amt)
    elif mode == "take": await execute("UPDATE users SET wallet=MAX(0,wallet-?) WHERE id=?", (amt, uid))
    else: await execute("UPDATE users SET wallet=? WHERE id=?", (amt, uid))
    await msg.reply(f"✅ <b>{esc(name)}</b> | {mode} {money(amt)} | New cash: <b>{money(await wallet(uid))}</b>")

@r.message(Command("addmoney"))
@owner_only
async def addmoney(msg: Message, u, command: CommandObject): await money_cmd(msg, command, "add")

@r.message(Command("takemoney"))
@owner_only
async def takemoney(msg: Message, u, command: CommandObject): await money_cmd(msg, command, "take")

@r.message(Command("setbal"))
@owner_only
async def setbal(msg: Message, u, command: CommandObject): await money_cmd(msg, command, "set")

@r.message(Command("revive"))
@owner_only
async def revive(msg: Message, u, command: CommandObject):
    uid, name, _ = await find_target(msg, command)
    if not uid: return await msg.reply("Reply / @user / ID do.")
    await execute("UPDATE users SET dead_until=0 WHERE id=?", (uid,)); await msg.reply(f"❤️ <b>{esc(name)}</b> revived!")

@r.message(Command("broadcast"))
@owner_only
async def broadcast(msg: Message, u, command: CommandObject):
    text = command.args or (msg.reply_to_message.text if msg.reply_to_message else None)
    if not text: return await msg.reply("Usage: <code>/broadcast message</code>")
    ids = [x["id"] for x in await fetchall("SELECT id FROM users WHERE banned=0")] + \
          [x["id"] for x in await fetchall("SELECT id FROM chats")]
    status = await msg.reply(f"📣 Sending to {len(ids)} chats…"); ok = 0
    for cid in ids:
        try: await bot.send_message(cid, f"📣 <b>ANNOUNCEMENT</b>\n{SEP}\n{esc(text)}"); ok += 1
        except Exception: pass
        await asyncio.sleep(0.05)
    await safe_edit(status, f"✅ Broadcast done: <b>{ok}/{len(ids)}</b> delivered.")

# ───────────────────────── RUN ─────────────────────────
async def keepalive_server():
    from aiohttp import web
    app = web.Application(); app.router.add_get("/", lambda _: web.Response(text="bot alive ✅"))
    runner = web.AppRunner(app); await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ["PORT"])).start()

async def main():
    global bot, db, BOT_USERNAME
    if not TOKEN: raise SystemExit("BOT_TOKEN environment variable set karo!")
    db = await aiosqlite.connect(DB_PATH); db.row_factory = aiosqlite.Row
    await db.executescript(SCHEMA); await db.commit()
    for sym, (_, _, p) in STOCKS.items():
        await execute("INSERT OR IGNORE INTO prices(sym,price,prev,base) VALUES(?,?,?,?)", (sym, p, p, p))
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    BOT_USERNAME = (await bot.get_me()).username
    dp = Dispatcher(); r.message.outer_middleware(Gate()); r.callback_query.outer_middleware(Gate())
    dp.include_router(r)
    await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in [
        ("start", "Main menu"), ("daily", "Daily reward"), ("bal", "Wallet"), ("games", "Play hub"),
        ("market", "Stock market"), ("shop", "Shop"), ("profile", "Rank & stats"), ("top", "Leaderboard"),
        ("help", "All commands")]])
    asyncio.create_task(market_loop())
    if os.getenv("PORT"): asyncio.create_task(keepalive_server())
    logging.info("Bot started as @%s", BOT_USERNAME)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
