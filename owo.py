"""
OwO-style economy bot  -  everything in ONE file.

Setup
  1) pip install -U discord.py
  2) Discord Developer Portal -> your app -> Bot:
       - copy the token
       - turn ON "Message Content Intent"
  3) Put the token below (TOKEN) or set the env variable DISCORD_TOKEN
  4) python owo_clone_bot.py

Prefix: "owo " (e.g. `owo hunt`), case-insensitive. Mentioning the bot works too.
Economy is separate per server. Data is stored in owo_clone.db (SQLite).
Type `owo help` in Discord for the full command list.

Admin-only commands (need the Administrator permission in that server):
  owo setcash [@user] <amount>      set balance        (amount: 1000000, 5m, 2.5k)
  owo addcash [@user] <amount>      add to balance
  owo removecash [@user] <amount>   remove from balance
  owo resetcash [@user]             back to starting cash
  owo additem <item> [qty] [@user]  lootbox, crate, ring, hunting, lucky, empowering, guard
  owo addanimal <emoji> [qty] [@user]
If you leave out the @user, it applies to yourself.
"""

import asyncio
import os
import random
import sqlite3
import time
import traceback
from collections import Counter

import discord
from discord.ext import commands

# ----------------------------------------------------------------- settings
TOKEN = os.getenv("DISCORD_TOKEN", "MTU4Mzg1NTc4NjI5ODE4MzczMg.GLh5XE.aOLV20KWsE-WnHZVBKTztNIIf_d-kZCQYtHxEs")
DB_PATH = "owo_clone.db"
COIN = "🪙"
START_CASH = 500
MAX_BET = 250_000
MAX_CASH = 10**15
HUNT_COOLDOWN = 15      # seconds
BATTLE_COOLDOWN = 15    # seconds
GEM_CHARGES = 25        # hunts/battles a gem lasts
AUTOHUNT_COST_PER_HOUR = 200

RARITIES = {
    "common":    {"weight": 60, "value": 1,    "animals": ["🐛", "🐜", "🐌", "🐞", "🦗", "🐟"]},
    "uncommon":  {"weight": 25, "value": 5,    "animals": ["🐶", "🐱", "🐭", "🐹", "🐰", "🐸"]},
    "rare":      {"weight": 10, "value": 25,   "animals": ["🦊", "🐼", "🐨", "🐯", "🦁", "🐮"]},
    "epic":      {"weight": 4,  "value": 150,  "animals": ["🦄", "🐉", "🦅", "🦈", "🐙"]},
    "legendary": {"weight": 1,  "value": 1000, "animals": ["🐲", "🦖", "🦕", "🐋"]},
}
RARITY_ORDER = list(RARITIES)
ANIMAL_RARITY = {a: r for r, d in RARITIES.items() for a in d["animals"]}
BASE_STATS = {  # (hp, attack) at level 1
    "common": (50, 10), "uncommon": (60, 12), "rare": (80, 16), "epic": (110, 22), "legendary": (160, 32),
}

SLOT_SYMBOLS = ["🍒", "🍋", "🍇", "🔔", "💎", "7️⃣"]
SLOT_WEIGHTS = [30, 25, 20, 15, 8, 2]
SLOT_PAYOUT = {"🍒": 3, "🍋": 4, "🍇": 5, "🔔": 8, "💎": 15, "7️⃣": 50}  # three of a kind

# key -> (emoji, name, profile column holding charges, description)
GEMS = {
    "gem_hunting":    ("💠", "Hunting Gem",    "g_hunt",    "+1 animal on every hunt"),
    "gem_lucky":      ("🍀", "Lucky Gem",      "g_lucky",   "better rarity odds on hunts"),
    "gem_empowering": ("⚔️", "Empowering Gem", "g_empower", "+25% attack in battles"),
    "gem_guard":      ("🛡️", "Guardian Gem",   "g_guard",   "+25% HP in battles"),
}
GEM_ALIASES = {"hunting": "gem_hunting", "lucky": "gem_lucky", "empowering": "gem_empowering",
               "empower": "gem_empowering", "guard": "gem_guard", "guardian": "gem_guard"}
GEM_DROP_WEIGHTS = {"gem_hunting": 35, "gem_lucky": 30, "gem_empowering": 20, "gem_guard": 15}

SHOP = {  # key -> (emoji, name, price)
    "lootbox": ("🎁", "Lootbox", 100),
    "crate":   ("📦", "Weapon Crate", 400),
    "ring":    ("💍", "Ring", 1000),
}
ITEM_NAMES = {k: f"{v[0]} {v[1]}" for k, v in SHOP.items()}
ITEM_NAMES.update({k: f"{v[0]} {v[1]}" for k, v in GEMS.items()})

WEAPON_KINDS = {"sword": "🗡️", "bow": "🏹", "axe": "🪓", "staff": "🪄", "spear": "🔱"}
WEAPON_TIERS = [  # (rarity, weight, (min attack, max attack))
    ("common", 60, (2, 5)), ("uncommon", 25, (5, 9)), ("rare", 10, (9, 15)),
    ("epic", 4, (15, 24)), ("legendary", 1, (24, 40)),
]

QUESTS = [  # (progress column, target, reward, text)
    ("hunts", 10, 300, "Hunt 10 times"),
    ("wins", 2, 400, "Win 2 battles"),
    ("games", 5, 300, "Play 5 gambling games"),
]

EIGHT_BALL = [
    "It is certain.", "Without a doubt.", "Yes, definitely.", "You may rely on it.", "Most likely.",
    "Signs point to yes.", "Reply hazy, try again.", "Ask again later.", "Better not tell you now.",
    "Cannot predict now.", "Don't count on it.", "My reply is no.", "My sources say no.",
    "Outlook not so good.", "Very doubtful.",
]

# ----------------------------------------------------------------- database
db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row
db.executescript(
    """
    CREATE TABLE IF NOT EXISTS users (
        guild_id INTEGER, user_id INTEGER,
        cash INTEGER NOT NULL DEFAULT 0,
        last_daily REAL NOT NULL DEFAULT 0,
        streak INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id)
    );
    CREATE TABLE IF NOT EXISTS zoo (
        guild_id INTEGER, user_id INTEGER, animal TEXT,
        count INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id, animal)
    );
    CREATE TABLE IF NOT EXISTS profile (
        guild_id INTEGER, user_id INTEGER,
        xp INTEGER NOT NULL DEFAULT 0, last_xp REAL NOT NULL DEFAULT 0,
        luck INTEGER NOT NULL DEFAULT 0, last_pray REAL NOT NULL DEFAULT 0,
        cookies INTEGER NOT NULL DEFAULT 0, last_cookie REAL NOT NULL DEFAULT 0,
        married_to INTEGER NOT NULL DEFAULT 0,
        pet TEXT NOT NULL DEFAULT '', team TEXT NOT NULL DEFAULT '',
        wins INTEGER NOT NULL DEFAULT 0, losses INTEGER NOT NULL DEFAULT 0,
        g_hunt INTEGER NOT NULL DEFAULT 0, g_lucky INTEGER NOT NULL DEFAULT 0,
        g_empower INTEGER NOT NULL DEFAULT 0, g_guard INTEGER NOT NULL DEFAULT 0,
        weapon_id INTEGER NOT NULL DEFAULT 0,
        auto_end REAL NOT NULL DEFAULT 0, auto_hours INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id)
    );
    CREATE TABLE IF NOT EXISTS items (
        guild_id INTEGER, user_id INTEGER, item TEXT,
        count INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id, item)
    );
    CREATE TABLE IF NOT EXISTS weapons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER, user_id INTEGER,
        kind TEXT, rarity TEXT, attack INTEGER
    );
    CREATE TABLE IF NOT EXISTS animal_xp (
        guild_id INTEGER, user_id INTEGER, animal TEXT,
        xp INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id, animal)
    );
    CREATE TABLE IF NOT EXISTS quests (
        guild_id INTEGER, user_id INTEGER, day TEXT,
        hunts INTEGER NOT NULL DEFAULT 0, wins INTEGER NOT NULL DEFAULT 0,
        games INTEGER NOT NULL DEFAULT 0, claimed INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id, day)
    );
    """
)
db.commit()


def ensure(g, u):
    db.execute(
        "INSERT OR IGNORE INTO users (guild_id, user_id, cash) VALUES (?, ?, ?)",
        (g, u, START_CASH),
    )


def get_cash(g, u):
    ensure(g, u)
    return db.execute(
        "SELECT cash FROM users WHERE guild_id=? AND user_id=?", (g, u)
    ).fetchone()["cash"]


def set_cash(g, u, amount):
    ensure(g, u)
    amount = max(0, min(int(amount), MAX_CASH))
    db.execute("UPDATE users SET cash=? WHERE guild_id=? AND user_id=?", (amount, g, u))
    db.commit()
    return amount


def add_cash(g, u, delta):
    return set_cash(g, u, get_cash(g, u) + delta)


def add_animal(g, u, animal, n=1):
    db.execute(
        """INSERT INTO zoo (guild_id, user_id, animal, count) VALUES (?, ?, ?, ?)
           ON CONFLICT(guild_id, user_id, animal) DO UPDATE SET count = count + ?""",
        (g, u, animal, n, n),
    )
    db.commit()


# ---- profile (internal field names only; never pass user text as a field)
def prof(g, u):
    db.execute("INSERT OR IGNORE INTO profile (guild_id, user_id) VALUES (?, ?)", (g, u))
    return db.execute("SELECT * FROM profile WHERE guild_id=? AND user_id=?", (g, u)).fetchone()


def pupdate(g, u, **fields):
    prof(g, u)
    cols = ", ".join(f"{k}=?" for k in fields)
    db.execute(f"UPDATE profile SET {cols} WHERE guild_id=? AND user_id=?", (*fields.values(), g, u))
    db.commit()


def padd(g, u, field, delta):
    prof(g, u)
    db.execute(f"UPDATE profile SET {field}={field}+? WHERE guild_id=? AND user_id=?", (delta, g, u))
    db.commit()


# ---- items
def item_count(g, u, item):
    row = db.execute(
        "SELECT count FROM items WHERE guild_id=? AND user_id=? AND item=?", (g, u, item)
    ).fetchone()
    return row["count"] if row else 0


def add_item(g, u, item, n):
    db.execute(
        """INSERT INTO items (guild_id, user_id, item, count) VALUES (?, ?, ?, ?)
           ON CONFLICT(guild_id, user_id, item) DO UPDATE SET count = MAX(0, count + ?)""",
        (g, u, item, max(0, n), n),
    )
    db.commit()


def take_item(g, u, item, n=1):
    if item_count(g, u, item) < n:
        return False
    add_item(g, u, item, -n)
    return True


# ---- levels
def user_level(xp):
    return int((xp / 40) ** 0.5) + 1


def level_floor(level):
    return 40 * (level - 1) ** 2


def animal_xp(g, u, animal):
    row = db.execute(
        "SELECT xp FROM animal_xp WHERE guild_id=? AND user_id=? AND animal=?", (g, u, animal)
    ).fetchone()
    return row["xp"] if row else 0


def animal_level_from_xp(xp):
    return 1 + int((xp / 30) ** 0.5)


def animal_level(g, u, animal):
    return animal_level_from_xp(animal_xp(g, u, animal))


def give_animal_xp(g, u, animal, amount):
    """Returns (old_level, new_level)."""
    old = animal_xp(g, u, animal)
    db.execute(
        """INSERT INTO animal_xp (guild_id, user_id, animal, xp) VALUES (?, ?, ?, ?)
           ON CONFLICT(guild_id, user_id, animal) DO UPDATE SET xp = xp + ?""",
        (g, u, animal, amount, amount),
    )
    db.commit()
    return animal_level_from_xp(old), animal_level_from_xp(old + amount)


# ---- quests
def today():
    return time.strftime("%Y-%m-%d", time.gmtime())


def quest_row(g, u):
    d = today()
    db.execute("INSERT OR IGNORE INTO quests (guild_id, user_id, day) VALUES (?, ?, ?)", (g, u, d))
    return db.execute(
        "SELECT * FROM quests WHERE guild_id=? AND user_id=? AND day=?", (g, u, d)
    ).fetchone()


def quest_add(g, u, key, n=1):
    quest_row(g, u)
    db.execute(
        f"UPDATE quests SET {key}={key}+? WHERE guild_id=? AND user_id=? AND day=?", (n, g, u, today())
    )
    db.commit()


# ----------------------------------------------------------------- helpers
def parse_amount(text, all_value=None):
    """'1000', '1,000', '5k', '2.5m', '1b', 'all' -> int (or None if invalid)."""
    t = str(text).lower().replace(",", "").replace("_", "").strip()
    if t == "all" and all_value is not None:
        return int(all_value)
    mult = 1
    if t and t[-1] in "kmb":
        mult = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}[t[-1]]
        t = t[:-1]
    try:
        return int(t) * mult
    except ValueError:
        try:
            return int(float(t) * mult)
        except (ValueError, OverflowError):
            return None


def read_bet(text, balance):
    amt = parse_amount(text, min(balance, MAX_BET))
    if amt is None or amt < 1:
        return None, "enter a valid bet (e.g. `100`, `1k`, `all`)."
    if amt > MAX_BET:
        return None, f"the max bet is **{MAX_BET:,}**."
    if amt > balance:
        return None, "you don't have enough cowoncy!"
    return amt, None


def fmt_time(seconds):
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m}m {s}s" if h else (f"{m}m {s}s" if m else f"{s}s")


def bar(frac, width=10):
    n = max(0, min(width, round(frac * width)))
    return "▰" * n + "▱" * (width - n)


NO_PINGS = discord.AllowedMentions.none()


def hunt_weights(lucky_gem=False, luck_point=False):
    w = [RARITIES[n]["weight"] for n in RARITY_ORDER]
    if lucky_gem:
        w = [x * (2 if i >= 2 else 1) for i, x in enumerate(w)]
    if luck_point:
        w = [x * (3 if i >= 2 else 1) for i, x in enumerate(w)]
    return w


def roll_animal(weights):
    rarity = random.choices(RARITY_ORDER, weights)[0]
    return random.choice(RARITIES[rarity]["animals"])


# ----------------------------------------------------------------- bot setup
def get_prefix(bot_, message):
    c = message.content
    if c[:4].lower() == "owo ":
        return c[:4]
    return commands.when_mentioned(bot_, message)


intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(
    command_prefix=get_prefix,
    intents=intents,
    help_command=None,
    case_insensitive=True,
    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False),
)


class NotAdmin(commands.CheckFailure):
    pass


def admin_only():
    async def predicate(ctx):
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
        if not ctx.author.guild_permissions.administrator:
            raise NotAdmin()
        return True

    return commands.check(predicate)


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} ({bot.user.id}) - prefix: 'owo '")


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.CommandOnCooldown):
        await ctx.send(f"⏱ | **{ctx.author.display_name}**, slow down! Try again in **{error.retry_after:.0f}s**.")
    elif isinstance(error, NotAdmin):
        await ctx.send("🚫 | Only **server administrators** can use this command.")
    elif isinstance(error, commands.NoPrivateMessage):
        await ctx.send("🚫 | This command only works in a server.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(f"❌ | Missing `{error.param.name}`. Try `owo help`.")
    elif isinstance(error, commands.BadArgument):
        await ctx.send("❌ | I couldn't understand that argument. Try `owo help`.")
    else:
        traceback.print_exception(type(error), error, error.__traceback__)


@bot.event
async def on_command_completion(ctx):
    """Every successful command gives a little XP (max once per 8 seconds)."""
    if ctx.guild is None:
        return
    g, u = ctx.guild.id, ctx.author.id
    p = prof(g, u)
    now = time.time()
    if now - p["last_xp"] < 8:
        return
    new_xp = p["xp"] + random.randint(5, 15)
    old_lvl, new_lvl = user_level(p["xp"]), user_level(new_xp)
    pupdate(g, u, xp=new_xp, last_xp=now)
    if new_lvl > old_lvl:
        reward = new_lvl * 50
        add_cash(g, u, reward)
        await ctx.send(f"🆙 | **{ctx.author.display_name}** reached level **{new_lvl}**! +**{reward:,}** {COIN}")


# ----------------------------------------------------------------- help
@bot.command(name="help")
async def help_cmd(ctx):
    e = discord.Embed(title="Command List", color=0xFF8FB1)
    e.add_field(name="Economy", value=(
        "`owo cash [@user]` `owo daily` `owo give @user <amt>`\n"
        "`owo lb` / `owo rank <cash|level|zoo|cookies|wins>`\n"
        "`owo shop` `owo buy <item> [qty]` `owo inv`"), inline=False)
    e.add_field(name="Animals & battles", value=(
        f"`owo hunt` ({HUNT_COOLDOWN}s) `owo zoo [@user]` `owo sell <all|rarity>`\n"
        "`owo team` `owo team add <animal> [slot]` `owo team remove <slot>` `owo pet [animal]`\n"
        "`owo battle [@user]` - fight the bot or another player\n"
        "`owo autohunt [hours]` - huntbot, run it again to collect"), inline=False)
    e.add_field(name="Loot", value=(
        "`owo lootbox [n|all]` - open lootboxes for gems\n"
        "`owo use <hunting|lucky|empowering|guard>` - activate a gem (25 charges)\n"
        "`owo crate [n]` - open weapon crates, `owo weapon`, `owo equip <id>`"), inline=False)
    e.add_field(name="Social", value=(
        "`owo marry @user` `owo divorce` `owo hug|kiss|pat|slap @user`\n"
        "`owo cookie @user` `owo pray [@user]` `owo curse @user`"), inline=False)
    e.add_field(name="Games & fun", value=(
        "`owo cf <bet> [h|t]` `owo slots <bet>` `owo bj <bet>`\n"
        "`owo rps <r|p|s> [bet]` `owo 8b <question>` `owo emoji <custom emoji>`"), inline=False)
    e.add_field(name="Progress", value="`owo profile [@user]` `owo level` `owo quest` `owo checklist`", inline=False)
    await ctx.send(embed=e)


# ----------------------------------------------------------------- economy
@bot.command(name="cash", aliases=["cowoncy", "money", "balance", "bal"])
@commands.guild_only()
async def cash_cmd(ctx, member: discord.Member = None):
    member = member or ctx.author
    bal = get_cash(ctx.guild.id, member.id)
    await ctx.send(f"💰 | **{member.display_name}**, you currently have **{bal:,}** {COIN} cowoncy!")


@bot.command()
@commands.guild_only()
async def daily(ctx):
    g, u = ctx.guild.id, ctx.author.id
    ensure(g, u)
    row = db.execute("SELECT last_daily, streak FROM users WHERE guild_id=? AND user_id=?", (g, u)).fetchone()
    now = time.time()
    since = now - row["last_daily"]
    if since < 86400:
        await ctx.send(f"⏱ | **{ctx.author.display_name}**, your next daily is in **{fmt_time(86400 - since)}**.")
        return
    streak = row["streak"] + 1 if since < 172800 else 1
    reward = 100 + min(streak, 30) * 10 + random.randint(0, 50)
    db.execute("UPDATE users SET last_daily=?, streak=? WHERE guild_id=? AND user_id=?", (now, streak, g, u))
    new = add_cash(g, u, reward)
    await ctx.send(
        f"🎁 | **{ctx.author.display_name}**, you got **{reward:,}** {COIN} cowoncy! "
        f"(Streak: **{streak}**) - balance: **{new:,}**"
    )


@bot.command(aliases=["send", "pay"])
@commands.guild_only()
async def give(ctx, member: discord.Member, amount: str):
    g = ctx.guild.id
    if member.bot or member.id == ctx.author.id:
        await ctx.send("❌ | You can't give cowoncy to that user.")
        return
    bal = get_cash(g, ctx.author.id)
    amt = parse_amount(amount, bal)
    if amt is None or amt < 1:
        await ctx.send("❌ | Enter a valid amount.")
        return
    if amt > bal:
        await ctx.send(f"❌ | **{ctx.author.display_name}**, you don't have enough cowoncy!")
        return
    add_cash(g, ctx.author.id, -amt)
    add_cash(g, member.id, amt)
    await ctx.send(
        f"💸 | **{ctx.author.display_name}** sent **{amt:,}** {COIN} to **{member.display_name}**!",
        allowed_mentions=NO_PINGS,
    )


RANKS = {
    "cash": ("SELECT user_id, cash AS v FROM users WHERE guild_id=? ORDER BY v DESC LIMIT 10",
             lambda v: f"{v:,} {COIN}"),
    "level": ("SELECT user_id, xp AS v FROM profile WHERE guild_id=? AND xp>0 ORDER BY v DESC LIMIT 10",
              lambda v: f"Lv {user_level(v)}"),
    "zoo": ("SELECT user_id, SUM(count) AS v FROM zoo WHERE guild_id=? GROUP BY user_id HAVING v>0 ORDER BY v DESC LIMIT 10",
            lambda v: f"{v:,} animals"),
    "cookies": ("SELECT user_id, cookies AS v FROM profile WHERE guild_id=? AND cookies>0 ORDER BY v DESC LIMIT 10",
                lambda v: f"{v:,} 🍪"),
    "wins": ("SELECT user_id, wins AS v FROM profile WHERE guild_id=? AND wins>0 ORDER BY v DESC LIMIT 10",
             lambda v: f"{v:,} wins"),
}


@bot.command(aliases=["leaderboard", "top"])
@commands.guild_only()
async def rank(ctx, kind: str = "cash"):
    kind = kind.lower()
    if kind not in RANKS:
        await ctx.send("❌ | Pick one of: " + ", ".join(RANKS) + ".")
        return
    sql, fmt = RANKS[kind]
    rows = db.execute(sql, (ctx.guild.id,)).fetchall()
    if not rows:
        await ctx.send("Nobody is on that leaderboard yet!")
        return
    lines = [f"**{i}.** <@{r['user_id']}> - **{fmt(r['v'])}**" for i, r in enumerate(rows, 1)]
    await ctx.send(
        embed=discord.Embed(title=f"{ctx.guild.name} - top {kind}", description="\n".join(lines), color=0xF1C40F),
        allowed_mentions=NO_PINGS,
    )


@bot.command()
@commands.guild_only()
async def lb(ctx):
    await rank(ctx, "cash")


# ----------------------------------------------------------------- shop / inventory / gems
@bot.command()
async def shop(ctx):
    lines = [f"{v[0]} **{v[1]}** - `{k}` - **{v[2]:,}** {COIN}" for k, v in SHOP.items()]
    lines.append("")
    lines.append("Buy with `owo buy <item> [qty]`. Gems come from lootboxes.")
    await ctx.send(embed=discord.Embed(title="🛒 Shop", description="\n".join(lines), color=0x3498DB))


@bot.command()
@commands.guild_only()
async def buy(ctx, item: str, qty: str = "1"):
    item = item.lower()
    if item not in SHOP:
        await ctx.send("❌ | Unknown item. See `owo shop`.")
        return
    n = parse_amount(qty)
    if n is None or not 1 <= n <= 100:
        await ctx.send("❌ | Quantity must be between 1 and 100.")
        return
    g, u = ctx.guild.id, ctx.author.id
    emoji, name, price = SHOP[item]
    cost = price * n
    if get_cash(g, u) < cost:
        await ctx.send(f"❌ | **{ctx.author.display_name}**, you need **{cost:,}** {COIN} for that!")
        return
    add_cash(g, u, -cost)
    add_item(g, u, item, n)
    await ctx.send(f"🛒 | **{ctx.author.display_name}** bought **{n}x** {emoji} {name} for **{cost:,}** {COIN}!")


@bot.command(aliases=["inventory", "items"])
@commands.guild_only()
async def inv(ctx):
    g, u = ctx.guild.id, ctx.author.id
    rows = db.execute("SELECT item, count FROM items WHERE guild_id=? AND user_id=? AND count>0", (g, u)).fetchall()
    p = prof(g, u)
    e = discord.Embed(title=f"{ctx.author.display_name}'s inventory", color=0x9B59B6)
    e.description = "\n".join(f"{ITEM_NAMES.get(r['item'], r['item'])} x{r['count']}" for r in rows) or "Empty!"
    active = [f"{v[0]} {v[1]}: **{p[v[2]]}** charges" for v in GEMS.values() if p[v[2]] > 0]
    if active:
        e.add_field(name="Active gems", value="\n".join(active), inline=False)
    wcount = db.execute("SELECT COUNT(*) AS c FROM weapons WHERE guild_id=? AND user_id=?", (g, u)).fetchone()["c"]
    e.set_footer(text=f"Weapons: {wcount} (owo weapon)  |  Luck points: {p['luck']}")
    await ctx.send(embed=e)


@bot.command()
@commands.guild_only()
async def lootbox(ctx, amount: str = "1"):
    g, u = ctx.guild.id, ctx.author.id
    have = item_count(g, u, "lootbox")
    n = have if amount.lower() == "all" else parse_amount(amount)
    if n is None or n < 1:
        await ctx.send("❌ | Use `owo lootbox`, `owo lootbox 5` or `owo lootbox all`.")
        return
    n = min(n, have, 25)
    if n < 1:
        await ctx.send(f"❌ | **{ctx.author.display_name}**, you have no lootboxes. Buy one with `owo buy lootbox` or find them hunting.")
        return
    take_item(g, u, "lootbox", n)
    keys, weights = list(GEM_DROP_WEIGHTS), list(GEM_DROP_WEIGHTS.values())
    got = Counter(random.choices(keys, weights, k=n))
    for k, c in got.items():
        add_item(g, u, k, c)
    lines = [f"{ITEM_NAMES[k]} x{c}" for k, c in got.items()]
    await ctx.send(f"🎁 | **{ctx.author.display_name}** opened **{n}** lootbox(es) and got:\n" + "\n".join(lines))


@bot.command()
@commands.guild_only()
async def use(ctx, gem: str):
    key = GEM_ALIASES.get(gem.lower().replace("gem_", ""))
    if key is None:
        await ctx.send("❌ | Gems: " + ", ".join(GEM_ALIASES) + ".")
        return
    g, u = ctx.guild.id, ctx.author.id
    if not take_item(g, u, key):
        await ctx.send(f"❌ | **{ctx.author.display_name}**, you don't have a {ITEM_NAMES[key]}.")
        return
    padd(g, u, GEMS[key][2], GEM_CHARGES)
    await ctx.send(f"✨ | **{ctx.author.display_name}** activated {ITEM_NAMES[key]} ({GEMS[key][3]}) for **{GEM_CHARGES}** uses!")


# ----------------------------------------------------------------- weapons
def weapon_line(w, equipped=False):
    emoji = WEAPON_KINDS.get(w["kind"], "⚔️")
    mark = " **(equipped)**" if equipped else ""
    return f"`#{w['id']}` {emoji} {w['rarity'].capitalize()} {w['kind'].capitalize()} (+{w['attack']} ATK){mark}"


@bot.command()
@commands.guild_only()
async def crate(ctx, amount: str = "1"):
    g, u = ctx.guild.id, ctx.author.id
    have = item_count(g, u, "crate")
    n = have if amount.lower() == "all" else parse_amount(amount)
    if n is None or n < 1:
        await ctx.send("❌ | Use `owo crate`, `owo crate 3` or `owo crate all`.")
        return
    n = min(n, have, 10)
    if n < 1:
        await ctx.send(f"❌ | **{ctx.author.display_name}**, you have no crates. Buy one with `owo buy crate` or find them hunting.")
        return
    take_item(g, u, "crate", n)
    lines = []
    for _ in range(n):
        rarity, _, (lo, hi) = random.choices(WEAPON_TIERS, [t[1] for t in WEAPON_TIERS])[0]
        kind = random.choice(list(WEAPON_KINDS))
        atk = random.randint(lo, hi)
        cur = db.execute(
            "INSERT INTO weapons (guild_id, user_id, kind, rarity, attack) VALUES (?, ?, ?, ?, ?)",
            (g, u, kind, rarity, atk),
        )
        db.commit()
        lines.append(weapon_line({"id": cur.lastrowid, "kind": kind, "rarity": rarity, "attack": atk}))
    await ctx.send(f"📦 | **{ctx.author.display_name}** opened {n} crate(s):\n" + "\n".join(lines))


@bot.command(aliases=["weapons"])
@commands.guild_only()
async def weapon(ctx):
    g, u = ctx.guild.id, ctx.author.id
    eq = prof(g, u)["weapon_id"]
    rows = db.execute(
        "SELECT * FROM weapons WHERE guild_id=? AND user_id=? ORDER BY attack DESC LIMIT 20", (g, u)
    ).fetchall()
    if not rows:
        await ctx.send("❌ | You have no weapons. Open crates with `owo crate`.")
        return
    await ctx.send(embed=discord.Embed(
        title=f"{ctx.author.display_name}'s weapons",
        description="\n".join(weapon_line(w, w["id"] == eq) for w in rows) + "\n\nEquip with `owo equip <id>`.",
        color=0xE67E22,
    ))


@bot.command()
@commands.guild_only()
async def equip(ctx, weapon_id: int):
    g, u = ctx.guild.id, ctx.author.id
    w = db.execute("SELECT * FROM weapons WHERE id=? AND guild_id=? AND user_id=?", (weapon_id, g, u)).fetchone()
    if not w:
        await ctx.send("❌ | You don't own a weapon with that id.")
        return
    pupdate(g, u, weapon_id=weapon_id)
    await ctx.send(f"✅ | Equipped {weapon_line(w)}.")


# ----------------------------------------------------------------- animals
@bot.command(aliases=["h"])
@commands.guild_only()
@commands.cooldown(1, HUNT_COOLDOWN, commands.BucketType.member)
async def hunt(ctx):
    g, u = ctx.guild.id, ctx.author.id
    p = prof(g, u)
    lucky, hunting, luck_pt = p["g_lucky"] > 0, p["g_hunt"] > 0, p["luck"] > 0
    weights = hunt_weights(lucky, luck_pt)
    caught = [roll_animal(weights) for _ in range(random.randint(1, 3) + (1 if hunting else 0))]
    for animal, c in Counter(caught).items():
        add_animal(g, u, animal, c)
    if lucky:
        padd(g, u, "g_lucky", -1)
    if hunting:
        padd(g, u, "g_hunt", -1)
    if luck_pt:
        padd(g, u, "luck", -1)
    notes = []
    if random.random() < 0.08:
        add_item(g, u, "lootbox", 1)
        notes.append("🎁 You found a **lootbox**!")
    if random.random() < 0.03:
        add_item(g, u, "crate", 1)
        notes.append("📦 You found a **weapon crate**!")
    quest_add(g, u, "hunts")
    text = f"🌱 | **{ctx.author.display_name}** hunted {' '.join(caught)}!" + (" ✨" if lucky or hunting or luck_pt else "")
    await ctx.send(text + ("\n" + "\n".join(notes) if notes else ""))


@bot.command(aliases=["z"])
@commands.guild_only()
async def zoo(ctx, member: discord.Member = None):
    member = member or ctx.author
    rows = db.execute(
        "SELECT animal, count FROM zoo WHERE guild_id=? AND user_id=? AND count>0",
        (ctx.guild.id, member.id),
    ).fetchall()
    have = {r["animal"]: r["count"] for r in rows}
    e = discord.Embed(title=f"{member.display_name}'s zoo", color=0x2ECC71)
    if not have:
        e.description = "Empty! Try `owo hunt`."
    for rarity, data in RARITIES.items():
        line = "  ".join(f"{a} x{have[a]}" for a in data["animals"] if a in have)
        if line:
            e.add_field(name=f"{rarity.capitalize()} ({data['value']} {COIN} each)", value=line, inline=False)
    await ctx.send(embed=e)


def team_list(g, u):
    return [a for a in prof(g, u)["team"].split(",") if a]


@bot.command()
@commands.guild_only()
async def sell(ctx, what: str = "all"):
    what = what.lower()
    if what == "all":
        rarities = list(RARITIES)
    elif what in RARITIES:
        rarities = [what]
    else:
        await ctx.send("❌ | Use `owo sell all` or a rarity: " + ", ".join(RARITIES) + ".")
        return
    g, u = ctx.guild.id, ctx.author.id
    keep_team = set(team_list(g, u))  # one copy of each team animal is kept
    total = sold = 0
    for r in rarities:
        for animal in RARITIES[r]["animals"]:
            row = db.execute(
                "SELECT count FROM zoo WHERE guild_id=? AND user_id=? AND animal=?", (g, u, animal)
            ).fetchone()
            if not row:
                continue
            n = row["count"] - (1 if animal in keep_team else 0)
            if n > 0:
                total += n * RARITIES[r]["value"]
                sold += n
                db.execute(
                    "UPDATE zoo SET count=count-? WHERE guild_id=? AND user_id=? AND animal=?", (n, g, u, animal)
                )
    db.commit()
    if sold == 0:
        await ctx.send(f"❌ | **{ctx.author.display_name}**, you have nothing to sell.")
        return
    add_cash(g, u, total)
    await ctx.send(f"💰 | **{ctx.author.display_name}** sold **{sold}** animals for **{total:,}** {COIN}!")


def owned_animals(g, u):
    rows = db.execute(
        "SELECT animal, count FROM zoo WHERE guild_id=? AND user_id=? AND count>0", (g, u)
    ).fetchall()
    return {r["animal"]: r["count"] for r in rows if r["animal"] in ANIMAL_RARITY}


def get_team(g, u):
    """Chosen team (max 3, only animals still owned); falls back to your 3 strongest."""
    owned = owned_animals(g, u)
    team = [a for a in team_list(g, u) if a in owned][:3]
    if not team:
        ranked = sorted(owned, key=lambda a: (RARITY_ORDER.index(ANIMAL_RARITY[a]), animal_xp(g, u, a)), reverse=True)
        team = ranked[:3]
    return team


@bot.group(invoke_without_command=True)
@commands.guild_only()
async def team(ctx):
    g, u = ctx.guild.id, ctx.author.id
    t = get_team(g, u)
    if not t:
        await ctx.send("❌ | You have no animals yet. Try `owo hunt`.")
        return
    lines = []
    for i, a in enumerate(t, 1):
        hp, atk = BASE_STATS[ANIMAL_RARITY[a]]
        lvl = animal_level(g, u, a)
        lines.append(f"**{i}.** {a} Lv {lvl} - {ANIMAL_RARITY[a]} (base HP {hp}, ATK {atk})")
    await ctx.send(embed=discord.Embed(
        title=f"{ctx.author.display_name}'s team",
        description="\n".join(lines) + "\n\n`owo team add <animal> [slot]` / `owo team remove <slot>`",
        color=0x1ABC9C,
    ))


@team.command(name="add")
async def team_add(ctx, animal: str, slot: int = 0):
    g, u = ctx.guild.id, ctx.author.id
    if animal not in owned_animals(g, u):
        await ctx.send("❌ | You don't own that animal. Use the emoji, e.g. `owo team add 🐶`.")
        return
    t = [a for a in team_list(g, u) if a in owned_animals(g, u)]
    if animal in t:
        await ctx.send("❌ | That animal is already in your team.")
        return
    if len(t) < 3 and slot == 0:
        t.append(animal)
    elif 1 <= slot <= 3:
        if slot > len(t):
            t.append(animal)
        else:
            t[slot - 1] = animal
    else:
        await ctx.send("❌ | Your team is full - give a slot (1-3) to replace one.")
        return
    pupdate(g, u, team=",".join(t[:3]))
    await ctx.send(f"✅ | Team: {' '.join(t[:3])}")


@team.command(name="remove")
async def team_remove(ctx, slot: int):
    g, u = ctx.guild.id, ctx.author.id
    t = team_list(g, u)
    if not 1 <= slot <= len(t):
        await ctx.send("❌ | No animal in that slot.")
        return
    t.pop(slot - 1)
    pupdate(g, u, team=",".join(t))
    await ctx.send(f"✅ | Team: {' '.join(t) if t else '(auto)'}")


@bot.command()
@commands.guild_only()
async def pet(ctx, animal: str = None):
    g, u = ctx.guild.id, ctx.author.id
    if animal is None:
        cur = prof(g, u)["pet"]
        await ctx.send(f"🐾 | **{ctx.author.display_name}**'s pet: {cur or 'none'}. Set one with `owo pet <animal>`.")
        return
    if animal not in owned_animals(g, u):
        await ctx.send("❌ | You don't own that animal.")
        return
    pupdate(g, u, pet=animal)
    await ctx.send(f"🐾 | **{ctx.author.display_name}**'s pet is now {animal}!")


# ----------------------------------------------------------------- huntbot
@bot.command(aliases=["huntbot", "ah"])
@commands.guild_only()
async def autohunt(ctx, hours: str = None):
    g, u = ctx.guild.id, ctx.author.id
    p = prof(g, u)
    now = time.time()
    name = ctx.author.display_name

    if p["auto_hours"] > 0:
        if now < p["auto_end"]:
            await ctx.send(f"🤖 | **{name}**, your huntbot is still hunting! Back in **{fmt_time(p['auto_end'] - now)}**.")
            return
        runs = p["auto_hours"] * 20
        weights = hunt_weights()
        caught = Counter()
        for _ in range(runs):
            for _ in range(random.randint(0, 2)):
                caught[roll_animal(weights)] += 1
        for animal, c in caught.items():
            add_animal(g, u, animal, c)
        pupdate(g, u, auto_hours=0, auto_end=0)
        by_rarity = Counter()
        for animal, c in caught.items():
            by_rarity[ANIMAL_RARITY[animal]] += c
        summary = ", ".join(f"{by_rarity[r]} {r}" for r in RARITY_ORDER if by_rarity[r]) or "nothing"
        await ctx.send(f"🤖 | **{name}**, your huntbot is back with **{sum(caught.values())}** animals: {summary}!")
        return

    if hours is None:
        await ctx.send(f"🤖 | Send the huntbot out with `owo autohunt <1-24>` - costs **{AUTOHUNT_COST_PER_HOUR}** {COIN} per hour. Run the command again when it's back.")
        return
    h = parse_amount(hours)
    if h is None or not 1 <= h <= 24:
        await ctx.send("❌ | Hours must be between 1 and 24.")
        return
    cost = h * AUTOHUNT_COST_PER_HOUR
    if get_cash(g, u) < cost:
        await ctx.send(f"❌ | **{name}**, you need **{cost:,}** {COIN} for that.")
        return
    add_cash(g, u, -cost)
    pupdate(g, u, auto_hours=h, auto_end=now + h * 3600)
    await ctx.send(f"🤖 | **{name}** sent the huntbot out for **{h}h** (cost **{cost:,}** {COIN}). Collect with `owo autohunt`.")


# ----------------------------------------------------------------- battles
def make_fighter(animal, lvl, atk_mult=1.0, hp_mult=1.0, bonus_atk=0):
    hp, atk = BASE_STATS[ANIMAL_RARITY[animal]]
    scale = 1 + 0.10 * (lvl - 1)
    mhp = max(1, int(hp * scale * hp_mult))
    return {"emoji": animal, "lvl": lvl, "hp": mhp, "max": mhp, "atk": max(1, int((atk * scale + bonus_atk) * atk_mult))}


def build_team(g, u, consume=False):
    """Fighters for a user (gems + weapon applied). Returns (fighters, used_gem_columns)."""
    p = prof(g, u)
    atk_mult = 1.25 if p["g_empower"] > 0 else 1.0
    hp_mult = 1.25 if p["g_guard"] > 0 else 1.0
    bonus = 0
    if p["weapon_id"]:
        w = db.execute("SELECT attack FROM weapons WHERE id=? AND guild_id=? AND user_id=?", (p["weapon_id"], g, u)).fetchone()
        bonus = w["attack"] if w else 0
    fighters = [make_fighter(a, animal_level(g, u, a), atk_mult, hp_mult, bonus) for a in get_team(g, u)]
    used = []
    if p["g_empower"] > 0:
        used.append("g_empower")
    if p["g_guard"] > 0:
        used.append("g_guard")
    if consume:
        for col in used:
            padd(g, u, col, -1)
    return fighters, used


def enemy_team(avg_level, n):
    weights = [RARITIES[r]["weight"] for r in RARITY_ORDER]
    out = []
    for _ in range(n):
        animal = roll_animal(weights)
        out.append(make_fighter(animal, max(1, avg_level + random.randint(-1, 1))))
    return out


def simulate(a_team, b_team):
    """Mutates fighters' hp. Returns 'a', 'b' or 'draw'."""
    for _ in range(40):
        alive_a = [f for f in a_team if f["hp"] > 0]
        alive_b = [f for f in b_team if f["hp"] > 0]
        if not alive_a or not alive_b:
            break
        hits = [(random.choice(alive_b), f["atk"]) for f in alive_a] + [(random.choice(alive_a), f["atk"]) for f in alive_b]
        for target, atk in hits:
            target["hp"] -= max(1, int(atk * random.uniform(0.8, 1.2)))
    ra = sum(max(0, f["hp"]) for f in a_team)
    rb = sum(max(0, f["hp"]) for f in b_team)
    if ra > 0 and rb == 0:
        return "a"
    if rb > 0 and ra == 0:
        return "b"
    if ra == rb:
        return "draw"
    return "a" if ra > rb else "b"


def team_text(fs):
    return "\n".join(
        f"{f['emoji']} Lv{f['lvl']} {bar(max(0, f['hp']) / f['max'], 5)} {max(0, f['hp'])}/{f['max']}" for f in fs
    ) or "-"


def award_team_xp(g, u, fighters, won):
    ups = []
    for f in fighters:
        old, new = give_animal_xp(g, u, f["emoji"], random.randint(25, 45) if won else random.randint(10, 20))
        if new > old:
            ups.append(f"{f['emoji']} Lv {new}")
    return ups


@bot.command(aliases=["b", "fight"])
@commands.guild_only()
@commands.cooldown(1, BATTLE_COOLDOWN, commands.BucketType.member)
async def battle(ctx, opponent: discord.Member = None):
    g, u = ctx.guild.id, ctx.author.id
    name = ctx.author.display_name
    mine, _ = build_team(g, u, consume=True)
    if not mine:
        await ctx.send(f"❌ | **{name}**, you have no animals to fight with. Try `owo hunt`!")
        return
    pvp = opponent is not None
    if pvp:
        if opponent.bot or opponent.id == u:
            await ctx.send("❌ | You can't battle that user.")
            return
        theirs, _ = build_team(g, opponent.id, consume=False)
        if not theirs:
            await ctx.send(f"❌ | **{opponent.display_name}** has no animals to fight with.")
            return
        enemy_name = opponent.display_name
    else:
        avg = max(1, round(sum(f["lvl"] for f in mine) / len(mine)))
        theirs = enemy_team(avg, len(mine))
        enemy_name = "Wild animals"

    result = simulate(mine, theirs)
    won = result == "a"
    e = discord.Embed(title="⚔️ Battle", color=0x2ECC71 if won else (0xE74C3C if result == "b" else 0x95A5A6))
    e.add_field(name=f"{name}'s team", value=team_text(mine), inline=True)
    e.add_field(name=f"{enemy_name}", value=team_text(theirs), inline=True)

    notes = []
    if won:
        padd(g, u, "wins", 1)
        quest_add(g, u, "wins")
        if pvp:
            padd(g, opponent.id, "losses", 1)
        else:
            prize = random.randint(20, 60)
            add_cash(g, u, prize)
            notes.append(f"You won **{prize}** {COIN}!")
        e.description = f"🏆 **{name}** wins!"
    elif result == "b":
        padd(g, u, "losses", 1)
        if pvp:
            padd(g, opponent.id, "wins", 1)
            quest_add(g, opponent.id, "wins")
        e.description = f"💀 **{name}** lost..."
    else:
        e.description = "🤝 It's a draw!"

    ups = award_team_xp(g, u, mine, won)
    if ups:
        notes.append("Level up: " + ", ".join(ups))
    if notes:
        e.set_footer(text="  |  ".join(n.replace("**", "") for n in notes))
    await ctx.send(embed=e)


# ----------------------------------------------------------------- profile / level / quests / checklist
@bot.command(aliases=["p"])
@commands.guild_only()
async def profile(ctx, member: discord.Member = None):
    member = member or ctx.author
    g, u = ctx.guild.id, member.id
    p = prof(g, u)
    lvl = user_level(p["xp"])
    lo, hi = level_floor(lvl), level_floor(lvl + 1)
    total_animals = sum(owned_animals(g, u).values())
    e = discord.Embed(title=f"{member.display_name}'s profile", color=0xFF8FB1)
    e.set_thumbnail(url=member.display_avatar.url)
    e.add_field(name="Level", value=f"**{lvl}**\n{bar((p['xp'] - lo) / (hi - lo))} {p['xp'] - lo}/{hi - lo} XP", inline=False)
    e.add_field(name="Cowoncy", value=f"{get_cash(g, u):,} {COIN}")
    e.add_field(name="Zoo", value=f"{total_animals:,} animals")
    e.add_field(name="Battles", value=f"{p['wins']}W / {p['losses']}L")
    e.add_field(name="Pet", value=p["pet"] or "none")
    e.add_field(name="Luck / Cookies", value=f"🍀 {p['luck']}  🍪 {p['cookies']}")
    e.add_field(name="Married to", value=f"<@{p['married_to']}>" if p["married_to"] else "nobody")
    await ctx.send(embed=e, allowed_mentions=NO_PINGS)


@bot.command(aliases=["lvl", "xp"])
@commands.guild_only()
async def level(ctx):
    p = prof(ctx.guild.id, ctx.author.id)
    lvl = user_level(p["xp"])
    lo, hi = level_floor(lvl), level_floor(lvl + 1)
    await ctx.send(
        f"🆙 | **{ctx.author.display_name}**, you are level **{lvl}**\n"
        f"{bar((p['xp'] - lo) / (hi - lo))} **{p['xp'] - lo}/{hi - lo}** XP to level {lvl + 1}"
    )


@bot.command(aliases=["quests"])
@commands.guild_only()
async def quest(ctx):
    g, u = ctx.guild.id, ctx.author.id
    q = quest_row(g, u)
    claimed = q["claimed"]
    lines, earned = [], 0
    for i, (key, target, reward, text) in enumerate(QUESTS):
        prog = q[key]
        done = prog >= target
        if done and not claimed & (1 << i):
            claimed |= 1 << i
            earned += reward
        status = "✅" if claimed & (1 << i) else "⬜"
        lines.append(f"{status} {text}: **{min(prog, target)}/{target}** (+{reward} {COIN})")
    if earned:
        db.execute("UPDATE quests SET claimed=? WHERE guild_id=? AND user_id=? AND day=?", (claimed, g, u, today()))
        db.commit()
        add_cash(g, u, earned)
        lines.append(f"\n🎉 Claimed **{earned:,}** {COIN}!")
    await ctx.send(embed=discord.Embed(title="📜 Daily quests (reset at 00:00 UTC)", description="\n".join(lines), color=0xF39C12))


@bot.command()
@commands.guild_only()
async def checklist(ctx):
    g, u = ctx.guild.id, ctx.author.id
    ensure(g, u)
    now = time.time()
    p = prof(g, u)
    q = quest_row(g, u)
    last_daily = db.execute("SELECT last_daily FROM users WHERE guild_id=? AND user_id=?", (g, u)).fetchone()["last_daily"]
    full = (1 << len(QUESTS)) - 1
    items = [
        ("Daily reward", now - last_daily < 86400),
        ("Hunted today", q["hunts"] > 0),
        ("Won a battle today", q["wins"] > 0),
        ("All quests claimed", q["claimed"] == full),
        ("Gave a cookie (12h)", now - p["last_cookie"] < 43200),
        ("Prayed (24h)", now - p["last_pray"] < 86400),
    ]
    await ctx.send(embed=discord.Embed(
        title=f"{ctx.author.display_name}'s checklist",
        description="\n".join(f"{'✅' if ok else '❌'} {label}" for label, ok in items),
        color=0x3498DB,
    ))


# ----------------------------------------------------------------- social
class ConfirmView(discord.ui.View):
    def __init__(self, target_id):
        super().__init__(timeout=60)
        self.target_id = target_id
        self.value = None

    async def interaction_check(self, interaction):
        if interaction.user.id != self.target_id:
            await interaction.response.send_message("This isn't for you.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success)
    async def accept(self, interaction, button):
        self.value = True
        await interaction.response.defer()
        self.stop()

    @discord.ui.button(label="Decline", style=discord.ButtonStyle.danger)
    async def decline(self, interaction, button):
        self.value = False
        await interaction.response.defer()
        self.stop()


@bot.command()
@commands.guild_only()
async def marry(ctx, member: discord.Member):
    g, u = ctx.guild.id, ctx.author.id
    if member.bot or member.id == u:
        await ctx.send("❌ | You can't marry that user.")
        return
    if prof(g, u)["married_to"]:
        await ctx.send("❌ | You're already married! Use `owo divorce` first.")
        return
    if prof(g, member.id)["married_to"]:
        await ctx.send(f"❌ | **{member.display_name}** is already married.")
        return
    if item_count(g, u, "ring") < 1:
        await ctx.send("❌ | You need a 💍 Ring. Buy one with `owo buy ring`.")
        return
    view = ConfirmView(member.id)
    msg = await ctx.send(
        f"💍 | {member.mention}, **{ctx.author.display_name}** wants to marry you! Do you accept?",
        view=view,
        allowed_mentions=discord.AllowedMentions(users=[member]),
    )
    await view.wait()
    if view.value and take_item(g, u, "ring"):
        pupdate(g, u, married_to=member.id)
        pupdate(g, member.id, married_to=u)
        await msg.edit(content=f"💞 | **{ctx.author.display_name}** and **{member.display_name}** are now married!", view=None)
    else:
        await msg.edit(content=f"💔 | **{member.display_name}** didn't accept the proposal.", view=None)


@bot.command()
@commands.guild_only()
async def divorce(ctx):
    g, u = ctx.guild.id, ctx.author.id
    partner = prof(g, u)["married_to"]
    if not partner:
        await ctx.send("❌ | You're not married.")
        return
    pupdate(g, u, married_to=0)
    pupdate(g, partner, married_to=0)
    await ctx.send(f"💔 | **{ctx.author.display_name}** divorced <@{partner}>.", allowed_mentions=NO_PINGS)


SOCIAL = {
    "hug": ("🤗", "hugged", "hugged themselves. Aww."),
    "kiss": ("😘", "kissed", "blew themselves a kiss."),
    "pat": ("🖐️", "patted", "patted their own head."),
    "slap": ("👋", "slapped", "slapped themselves. Ouch!"),
}


def make_social(cmd_name, emoji, verb, selfmsg):
    @bot.command(name=cmd_name)
    @commands.guild_only()
    async def _social(ctx, member: discord.Member):
        if member.id == ctx.author.id:
            await ctx.send(f"{emoji} | **{ctx.author.display_name}** {selfmsg}")
        else:
            await ctx.send(f"{emoji} | **{ctx.author.display_name}** {verb} **{member.display_name}**!")


for _n, (_e, _v, _s) in SOCIAL.items():
    make_social(_n, _e, _v, _s)


@bot.command()
@commands.guild_only()
async def cookie(ctx, member: discord.Member):
    g, u = ctx.guild.id, ctx.author.id
    if member.bot or member.id == u:
        await ctx.send("❌ | You can't give a cookie to that user.")
        return
    left = 43200 - (time.time() - prof(g, u)["last_cookie"])
    if left > 0:
        await ctx.send(f"⏱ | **{ctx.author.display_name}**, you can give another cookie in **{fmt_time(left)}**.")
        return
    pupdate(g, u, last_cookie=time.time())
    padd(g, member.id, "cookies", 1)
    total = prof(g, member.id)["cookies"]
    await ctx.send(f"🍪 | **{ctx.author.display_name}** gave **{member.display_name}** a cookie! (They have **{total}**)")


@bot.command()
@commands.guild_only()
async def pray(ctx, member: discord.Member = None):
    g, u = ctx.guild.id, ctx.author.id
    left = 300 - (time.time() - prof(g, u)["last_pray"])
    if left > 0:
        await ctx.send(f"⏱ | **{ctx.author.display_name}**, you can pray again in **{fmt_time(left)}**.")
        return
    target = member if member and not member.bot else ctx.author
    pupdate(g, u, last_pray=time.time())
    padd(g, target.id, "luck", 1)
    luck = prof(g, target.id)["luck"]
    if target.id == u:
        await ctx.send(f"🙏 | **{ctx.author.display_name}** prays... and gains a luck point! (🍀 {luck})")
    else:
        await ctx.send(f"🙏 | **{ctx.author.display_name}** prays for **{target.display_name}**! (🍀 {luck})")


@bot.command()
@commands.guild_only()
async def curse(ctx, member: discord.Member):
    g, u = ctx.guild.id, ctx.author.id
    if member.bot or member.id == u:
        await ctx.send("❌ | You can't curse that user.")
        return
    left = 300 - (time.time() - prof(g, u)["last_pray"])
    if left > 0:
        await ctx.send(f"⏱ | **{ctx.author.display_name}**, you can curse again in **{fmt_time(left)}**.")
        return
    pupdate(g, u, last_pray=time.time())
    if prof(g, member.id)["luck"] > 0:
        padd(g, member.id, "luck", -1)
        await ctx.send(f"👻 | **{ctx.author.display_name}** cursed **{member.display_name}** and took a luck point!")
    else:
        await ctx.send(f"👻 | **{ctx.author.display_name}** cursed **{member.display_name}**, but they have no luck to lose.")


# ----------------------------------------------------------------- gambling & fun
@bot.command(aliases=["cf", "flip"])
@commands.guild_only()
async def coinflip(ctx, bet: str, side: str = "h"):
    g, u, name = ctx.guild.id, ctx.author.id, ctx.author.display_name
    amt, err = read_bet(bet, get_cash(g, u))
    if err:
        await ctx.send(f"❌ | **{name}**, {err}")
        return
    pick = "t" if side.lower() in ("t", "tails") else "h"
    word = {"h": "heads", "t": "tails"}
    add_cash(g, u, -amt)
    quest_add(g, u, "games")
    msg = await ctx.send(f"🪙 | **{name}** spent **{amt:,}** and chose **{word[pick]}**... spinning!")
    await asyncio.sleep(1.5)
    result = random.choice("ht")
    if result == pick:
        new = add_cash(g, u, amt * 2)
        await msg.edit(content=f"🪙 | The coin landed on **{word[result]}**! **{name}** won **{amt * 2:,}** {COIN}! (balance: {new:,})")
    else:
        new = get_cash(g, u)
        await msg.edit(content=f"🪙 | The coin landed on **{word[result]}**... **{name}** lost **{amt:,}** {COIN}. (balance: {new:,})")


@bot.command(aliases=["s", "slot"])
@commands.guild_only()
async def slots(ctx, bet: str):
    g, u, name = ctx.guild.id, ctx.author.id, ctx.author.display_name
    amt, err = read_bet(bet, get_cash(g, u))
    if err:
        await ctx.send(f"❌ | **{name}**, {err}")
        return
    add_cash(g, u, -amt)
    quest_add(g, u, "games")
    msg = await ctx.send(f"🎰 | **{name}** bet **{amt:,}** {COIN}\n`[ 🎰 | 🎰 | 🎰 ]` spinning...")
    await asyncio.sleep(1.2)
    reels = random.choices(SLOT_SYMBOLS, SLOT_WEIGHTS, k=3)
    shown = " | ".join(reels)
    if reels[0] == reels[1] == reels[2]:
        win = amt * SLOT_PAYOUT[reels[0]]
        outcome = f"JACKPOT! **{name}** won **{win:,}** {COIN}!"
    elif len(set(reels)) == 2:
        win = amt
        outcome = f"Two of a kind - **{name}** got the bet back."
    else:
        win = 0
        outcome = f"No match - **{name}** lost **{amt:,}** {COIN}."
    new = add_cash(g, u, win) if win else get_cash(g, u)
    await msg.edit(content=f"🎰 | **{name}** bet **{amt:,}** {COIN}\n`[ {shown} ]`\n{outcome} (balance: {new:,})")


# ---- blackjack
RANKS_BJ = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
SUITS = ["♠", "♥", "♦", "♣"]


def draw_card():
    return (random.choice(RANKS_BJ), random.choice(SUITS))


def hand_value(hand):
    total = aces = 0
    for rank, _ in hand:
        if rank == "A":
            aces += 1
            total += 11
        elif rank in ("J", "Q", "K"):
            total += 10
        else:
            total += int(rank)
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def hand_text(hand):
    return " ".join(f"`{r}{s}`" for r, s in hand)


class BlackjackView(discord.ui.View):
    def __init__(self, uid, g, bet, name):
        super().__init__(timeout=90)
        self.uid, self.g, self.bet, self.name = uid, g, bet, name
        self.player = [draw_card(), draw_card()]
        self.dealer = [draw_card(), draw_card()]
        self.msg = None
        self.done = False

    async def interaction_check(self, interaction):
        if interaction.user.id != self.uid:
            await interaction.response.send_message("This isn't your game.", ephemeral=True)
            return False
        return True

    def embed(self, reveal=False, result=None, color=0x2C3E50):
        e = discord.Embed(title=f"🃏 Blackjack - bet {self.bet:,} {COIN}", color=color)
        e.add_field(name=f"{self.name} ({hand_value(self.player)})", value=hand_text(self.player), inline=False)
        if reveal:
            e.add_field(name=f"Dealer ({hand_value(self.dealer)})", value=hand_text(self.dealer), inline=False)
        else:
            r, s = self.dealer[0]
            e.add_field(name="Dealer", value=f"`{r}{s}` `??`", inline=False)
        if result:
            e.description = result
        return e

    async def finish(self, interaction=None):
        if self.done:
            return
        self.done = True
        pv = hand_value(self.player)
        if pv <= 21:
            while hand_value(self.dealer) < 17:
                self.dealer.append(draw_card())
        dv = hand_value(self.dealer)
        player_bj = len(self.player) == 2 and pv == 21
        dealer_bj = len(self.dealer) == 2 and dv == 21
        if pv > 21:
            payout, text, color = 0, f"💥 Bust! You lost **{self.bet:,}** {COIN}.", 0xE74C3C
        elif player_bj and not dealer_bj:
            payout = self.bet * 5 // 2
            text, color = f"🃏 Blackjack! You won **{payout - self.bet:,}** {COIN}!", 0x2ECC71
        elif dv > 21 or pv > dv:
            payout = self.bet * 2
            text, color = f"🏆 You won **{self.bet:,}** {COIN}!", 0x2ECC71
        elif pv == dv:
            payout, text, color = self.bet, "🤝 Push - you got your bet back.", 0x95A5A6
        else:
            payout, text, color = 0, f"😔 Dealer wins. You lost **{self.bet:,}** {COIN}.", 0xE74C3C
        if payout:
            add_cash(self.g, self.uid, payout)
        text += f"\nBalance: **{get_cash(self.g, self.uid):,}** {COIN}"
        e = self.embed(reveal=True, result=text, color=color)
        self.stop()
        if interaction is not None:
            await interaction.response.edit_message(embed=e, view=None)
        elif self.msg is not None:
            await self.msg.edit(embed=e, view=None)

    @discord.ui.button(label="Hit", style=discord.ButtonStyle.primary)
    async def hit(self, interaction, button):
        self.player.append(draw_card())
        if hand_value(self.player) >= 21:
            await self.finish(interaction)
        else:
            await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Stand", style=discord.ButtonStyle.secondary)
    async def stand(self, interaction, button):
        await self.finish(interaction)

    async def on_timeout(self):
        await self.finish(None)


@bot.command(aliases=["bj"])
@commands.guild_only()
async def blackjack(ctx, bet: str):
    g, u, name = ctx.guild.id, ctx.author.id, ctx.author.display_name
    amt, err = read_bet(bet, get_cash(g, u))
    if err:
        await ctx.send(f"❌ | **{name}**, {err}")
        return
    add_cash(g, u, -amt)
    quest_add(g, u, "games")
    view = BlackjackView(u, g, amt, name)
    view.msg = await ctx.send(embed=view.embed(), view=view)
    if hand_value(view.player) == 21:
        await view.finish(None)


RPS = {"r": ("rock", "✊"), "p": ("paper", "✋"), "s": ("scissors", "✌️")}
RPS_ALIAS = {"rock": "r", "paper": "p", "scissors": "s", "r": "r", "p": "p", "s": "s"}


@bot.command()
@commands.guild_only()
async def rps(ctx, choice: str, bet: str = "0"):
    g, u, name = ctx.guild.id, ctx.author.id, ctx.author.display_name
    pick = RPS_ALIAS.get(choice.lower())
    if pick is None:
        await ctx.send("❌ | Choose `rock`, `paper` or `scissors` (or r/p/s).")
        return
    amt = 0
    if bet.strip() not in ("", "0"):
        amt, err = read_bet(bet, get_cash(g, u))
        if err:
            await ctx.send(f"❌ | **{name}**, {err}")
            return
        add_cash(g, u, -amt)
        quest_add(g, u, "games")
    bot_pick = random.choice(list(RPS))
    beats = {"r": "s", "p": "r", "s": "p"}
    line = f"{RPS[pick][1]} vs {RPS[bot_pick][1]}"
    if pick == bot_pick:
        add_cash(g, u, amt)
        out = "It's a tie!"
    elif beats[pick] == bot_pick:
        add_cash(g, u, amt * 2)
        out = f"**{name}** wins" + (f" **{amt:,}** {COIN}!" if amt else "!")
    else:
        out = f"**{name}** loses" + (f" **{amt:,}** {COIN}." if amt else ".")
    await ctx.send(f"✂️ | {line} - {out}")


@bot.command(name="8b", aliases=["8ball"])
async def eight_ball(ctx, *, question: str = ""):
    if not question:
        await ctx.send("🎱 | Ask me something! `owo 8b will I be rich?`")
        return
    await ctx.send(f"🎱 | **{ctx.author.display_name}**, {random.choice(EIGHT_BALL)}")


@bot.command()
async def emoji(ctx, emoji_text: str):
    e = discord.PartialEmoji.from_str(emoji_text)
    if e.is_custom_emoji():
        await ctx.send(embed=discord.Embed(title=f":{e.name}:", color=0xFF8FB1).set_image(url=e.url))
    else:
        await ctx.send("❌ | Give me a custom server emoji, like `owo emoji <:name:123456789>`.")


# ----------------------------------------------------------------- admin tools
async def admin_args(ctx, first, second):
    """`cmd <amount>` -> yourself, `cmd @user <amount>` -> that member."""
    if second is None:
        member, raw = ctx.author, first
    else:
        try:
            member = await commands.MemberConverter().convert(ctx, first)
        except commands.BadArgument:
            await ctx.send("❌ | I couldn't find that member.")
            return None
        raw = second
    val = parse_amount(raw)
    if val is None or val < 0:
        await ctx.send("❌ | Invalid amount. Example: `owo setcash @user 5m` or `owo setcash 1000000`.")
        return None
    return member, val


@bot.command(aliases=["setcowoncy"])
@admin_only()
async def setcash(ctx, first: str, second: str = None):
    parsed = await admin_args(ctx, first, second)
    if not parsed:
        return
    member, val = parsed
    new = set_cash(ctx.guild.id, member.id, val)
    await ctx.send(f"✅ | Set **{member.display_name}**'s balance to **{new:,}** {COIN}.", allowed_mentions=NO_PINGS)


@bot.command(aliases=["addcowoncy"])
@admin_only()
async def addcash(ctx, first: str, second: str = None):
    parsed = await admin_args(ctx, first, second)
    if not parsed:
        return
    member, val = parsed
    new = add_cash(ctx.guild.id, member.id, val)
    await ctx.send(f"✅ | Added **{val:,}** {COIN} to **{member.display_name}**. Balance: **{new:,}**.", allowed_mentions=NO_PINGS)


@bot.command(aliases=["removecowoncy", "takecash"])
@admin_only()
async def removecash(ctx, first: str, second: str = None):
    parsed = await admin_args(ctx, first, second)
    if not parsed:
        return
    member, val = parsed
    new = add_cash(ctx.guild.id, member.id, -val)
    await ctx.send(f"✅ | Removed **{val:,}** {COIN} from **{member.display_name}**. Balance: **{new:,}**.", allowed_mentions=NO_PINGS)


@bot.command()
@admin_only()
async def resetcash(ctx, member: discord.Member = None):
    member = member or ctx.author
    new = set_cash(ctx.guild.id, member.id, START_CASH)
    await ctx.send(f"✅ | Reset **{member.display_name}**'s balance to **{new:,}** {COIN}.", allowed_mentions=NO_PINGS)


@bot.command()
@admin_only()
async def additem(ctx, item: str, qty: str = "1", member: discord.Member = None):
    member = member or ctx.author
    key = item.lower()
    key = GEM_ALIASES.get(key.replace("gem_", ""), key)
    if key not in ITEM_NAMES:
        await ctx.send("❌ | Items: lootbox, crate, ring, hunting, lucky, empowering, guard.")
        return
    n = parse_amount(qty)
    if n is None or not 1 <= n <= 100_000:
        await ctx.send("❌ | Quantity must be between 1 and 100,000.")
        return
    add_item(ctx.guild.id, member.id, key, n)
    await ctx.send(f"✅ | Gave **{member.display_name}** **{n:,}x** {ITEM_NAMES[key]}.", allowed_mentions=NO_PINGS)


@bot.command()
@admin_only()
async def addanimal(ctx, animal: str, qty: str = "1", member: discord.Member = None):
    member = member or ctx.author
    if animal not in ANIMAL_RARITY:
        await ctx.send("❌ | Unknown animal. Use one from `owo zoo`, e.g. `owo addanimal 🐲 5`.")
        return
    n = parse_amount(qty)
    if n is None or not 1 <= n <= 100_000:
        await ctx.send("❌ | Quantity must be between 1 and 100,000.")
        return
    add_animal(ctx.guild.id, member.id, animal, n)
    await ctx.send(f"✅ | Gave **{member.display_name}** **{n:,}x** {animal}.", allowed_mentions=NO_PINGS)


# ----------------------------------------------------------------- run
if __name__ == "__main__":
    if TOKEN == "PUT_YOUR_BOT_TOKEN_HERE":
        raise SystemExit("Set your bot token in TOKEN or the DISCORD_TOKEN environment variable.")
    bot.run(TOKEN)