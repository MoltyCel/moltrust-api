#!/usr/bin/env python3
"""
MolTrust — USDC Payment Poller
Polls Base L2 for incoming USDC transfers to MoltGuard wallet via web3.py.
Writes to payment_events + usdc_deposits, sends Telegram alerts.
Runs hourly via cron.

Note: Basescan V1 API is deprecated (2026-04), V2 requires paid plan for Base.
Uses eth_getLogs via 1rpc.io/base instead.
"""
import json, os, sys, logging, urllib.request, datetime, asyncio
from pathlib import Path
from web3 import Web3

# Der Pfad zum Repo, aus der Datei selbst. Python legt beim Skriptaufruf
# das Verzeichnis des Skripts auf sys.path, nicht das
# Arbeitsverzeichnis — ohne diese Zeile braucht der Aufruf ein
# PYTHONPATH aus der Crontab, und eine Crontab, die den Suchpfad setzt,
# ist dieselbe unsichtbare Ueberstimmung wie POLL_RPC_URL am 09.10.2026.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import notify
from app.payment_address import payment_address

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("poll_payments")

# --- Config ---
USDC_CONTRACT = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
USDC_DECIMALS = 6
CREDITS_PER_USDC = 100
# Der Name sagt, was gelesen wird. Bis zum 09.10.2026 hiess diese Variable
# BASE_RPC und las POLL_RPC_URL — deshalb fand die URL-Durchsicht vom 07.10.
# diese Stelle nicht, und deshalb lief der Poller sechzehn Stunden gegen
# mainnet.base.org, waehrend BASE_RPC in den Secrets auf den eigenen Anbieter
# zeigte. Die Crontab setzte POLL_RPC_URL fest und ueberstimmte alles.

# Blocks per eth_getLogs call. Fifty was the ceiling of 1rpc.io/base, and the
# default stayed there after the endpoint moved. Fifty times the two hundred
# chunks below is ten thousand blocks an hour, while Base produces eighteen
# hundred — a backlog of 28,900 blocks, as on 2026-10-09, would have taken
# three hours to clear, and only if nothing failed. Two thousand is what the
# configured endpoint answered during the manual catch-up that day: 28,932
# blocks in fifteen chunks, none refused.
CHUNK_BLOCKS = int(os.environ.get("POLL_CHUNK_BLOCKS", "2000"))

# Ceiling on work per run so a large backlog is worked off over successive
# cron runs instead of one unbounded hour-long scan.
MAX_CHUNKS_PER_RUN = int(os.environ.get("POLL_MAX_CHUNKS_PER_RUN", "200"))

# Alert when the cursor falls this far behind the chain tip. Six hundred blocks
# is about twenty minutes at two seconds a block.
#
# It was 43,200 — roughly a day. On 2026-10-09 the poller stood still for
# sixteen hours and the backlog alarm never fired; what reported was the failed
# call, forty minutes after the standstill began and only because the call
# failed. A poller that stops succeeding quietly looks exactly like one with
# nothing to do, and the lag is the signal that tells them apart.
# Aus dem Takt gerechnet, nicht geraten.
#
# Base erzeugt einen Block je zwei Sekunden: 1800 je Stunde. Der Poller laeuft
# stuendlich (Crontab-Zeile 58, `0 * * * *`), also ist der Cursor zu Beginn
# jedes Laufs rund 1800 Bloecke hinter der Spitze. Das ist der Takt und kein
# Rueckstand.
#
# Die Schwelle muss darueber liegen, sonst meldet die Wache jeden Lauf. Genau
# das ist am 09.10.2026 passiert: 43200 (etwa ein Tag) hat den
# sechzehnstuendigen Stillstand nie erreicht, und die Korrektur auf 600 lag
# unter dem Takt und meldete elf Mal an einem Tag, waehrend jede Laufzeile mit
# `rueckstand=0 ergebnis=ok` endete.
#
# Drei Takte: ein Lauf, der einmal aussetzt, bleibt still; zwei ausgesetzte
# Laeufe melden. Ein echter Stillstand ist damit nach drei Stunden sichtbar,
# nicht nach einem Tag und nicht jede Stunde.
# Rueckfallwert, kein Messwert. Base erzeugte bis zum 05.11.2026 einen Block je
# zwei Sekunden; seit dem 05.11. sind es rund fuenf je Sekunde (gemessen am
# 07.11.: 18000 Bloecke je Stunde statt 1800). Eine festgeschriebene Blockrate
# ist damit eine Zahl, die altert, waehrend der Code gleich bleibt — gebraucht
# wird sie nur noch, wenn die Messung an der Kette scheitert.
BLOECKE_JE_SEKUNDE = 0.5          # Rueckfall: ein Block je zwei Sekunden
LAUFABSTAND_SEKUNDEN = 3600       # Crontab-Zeile 58: stuendlich
BLOECKE_JE_LAUF = int(LAUFABSTAND_SEKUNDEN * BLOECKE_JE_SEKUNDE)   # 1800
LAG_ALERT_BLOCKS = int(os.environ.get(
    "POLL_LAG_ALERT_BLOCKS", str(3 * BLOECKE_JE_LAUF)))            # 5400

from app.base_rpc import base_rpc_url  # noqa: E402
from monitor.hexutil import hex0x as _hex0x, TRANSFER_TOPIC  # noqa: E402
# A transfer from one of our own wallets is not a payment (ops job C4).
from app.own_addresses import OWN_ADDRESSES, is_own_address  # noqa: E402,F401

def rpc_host() -> str:
    """Nur der Host des Endpunkts.

    Der konfigurierte Endpunkt traegt den Schluessel im Pfad. Ein Protokoll,
    das die ganze URL schreibt, legt ihn im Klartext ab — derselbe Fehler, der
    am 20.09.2026 den Telegram-Token 220-mal in watchdog.log geschrieben hat.
    Beim ersten Probelauf am 09.10. stand er genau so in der Laufzeile.
    """
    from urllib.parse import urlparse
    return urlparse(base_rpc_url()).netloc or "?"


_w3_cache = None


def w3_client():
    """Der Web3-Client, beim ersten Gebrauch gebaut.

    Nicht beim Import: `base_rpc_url()` bricht ab, wenn BASE_RPC fehlt, und
    ein Modul zu importieren ist keine Benutzung des Endpunkts. Sonst faellt
    jeder Testlauf ohne gesetzte Variable schon beim Import um.
    """
    global _w3_cache
    if _w3_cache is None:
        _w3_cache = Web3(Web3.HTTPProvider(base_rpc_url()))
    return _w3_cache

# Secrets
def load_secret(name):
    secrets = {}
    with open(Path.home() / ".moltrust_secrets") as f:
        for line in f:
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                secrets[k.strip()] = v.strip()
    return secrets.get(name, "")

TELEGRAM_BOT_TOKEN = load_secret("TELEGRAM_BOT_TOKEN")

# State file
STATE_FILE = Path.home() / "moltstack/monitor/.poll_state.json"

def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"last_block": 0}

def save_state(state):
    STATE_FILE.write_text(json.dumps(state, indent=2))

class _AlreadyDeposited(Exception):
    """The transfer already has a usdc_deposits row; leave the transaction."""


class _AlreadyRedeemed(Exception):
    """An x402 rail already holds the transfer in x402_receipts."""


# Restored 2026-10-12 (ops proposal C3). #689 (2026-10-09) removed this function
# while main() still calls it, so every run that found a transfer died with a
# NameError and the cursor stood still. The address it records now comes from
# payment_address() like every other reader (#755).
async def record_to_db(tx_hash, from_addr, usdc_amount, block_num, timestamp):
    """Record payment in payment_events + usdc_deposits tables."""
    try:
        import asyncpg
        # Same selection the app makes (app/main.py:228): DB_HOST / DB_NAME with
        # a DATABASE_URL override. The previous version read DATABASE_URL from
        # the secrets file and otherwise hardcoded the live database, so it
        # ignored the DB_NAME the test suite sets — a test run wrote into
        # production. A money path has to be isolatable.
        db_url = os.environ.get("DATABASE_URL") or load_secret("DATABASE_URL")
        if db_url:
            conn = await asyncpg.connect(db_url)
        else:
            conn = await asyncpg.connect(
                host=os.environ.get("DB_HOST", "localhost"),
                database=os.environ.get("DB_NAME", "moltstack"),
                user=os.environ.get("DB_USER", "moltstack"),
            )
        try:
            credits = int(usdc_amount * CREDITS_PER_USDC)

            # Deduplicate against BOTH tables. payment_events alone was not
            # enough: /credits/deposit writes usdc_deposits, so a transaction a
            # user had already claimed there would be granted a second time.
            existing = await conn.fetchval(
                "SELECT 1 FROM payment_events WHERE tx_hash = $1"
                " UNION ALL SELECT 1 FROM usdc_deposits WHERE tx_hash = $1 LIMIT 1",
                tx_hash
            )
            if existing:
                return False

            # DID reverse-lookup. The previous query read wallet_links, a table
            # that exists in neither the live nor the sandbox database — it
            # raised on every payment, was swallowed by the outer handler, and
            # the payment was silently dropped. agents.wallet_address is the
            # real binding: written by POST /identity/bind after an ECDSA
            # signature check, and the same anchor /credits/deposit uses.
            did = await conn.fetchval(
                "SELECT did FROM agents WHERE LOWER(wallet_address) = LOWER($1)",
                from_addr
            )

            # Write to payment_events (spec table)
            received_at = datetime.datetime.fromtimestamp(timestamp)
            await conn.execute("""
                INSERT INTO payment_events
                    (tx_hash, from_address, to_address, amount_usdc, token, did, received_at)
                VALUES ($1, $2, $3, $4, 'USDC', $5, $6)
                ON CONFLICT (tx_hash) DO NOTHING
            """, tx_hash, from_addr, payment_address(), usdc_amount, did, received_at)

            # Write to usdc_deposits only for a known sender. The previous code
            # wrote to_did='unknown', which (a) violates the foreign key to
            # agents(did) and (b) would consume the tx_hash under the UNIQUE
            # constraint, so the genuine owner claiming later via
            # /credits/deposit got 409 "already claimed" and never received the
            # credits. An unbound sender now leaves usdc_deposits untouched and
            # the transaction stays claimable.
            if not did:
                log.info("  sender %s not bound to a DID — left claimable", from_addr[:12])
                return True

            # Deposit row, shared claim and credit grant in one transaction.
            # BASE_ADDR is also the x402 payTo: a transfer MoltGuard already
            # redeemed sits in x402_receipts and is not a deposit (ops
            # KLASSEN-SWEEP-1219, K6-04). Until 19.12.2026 this path credited
            # every x402 payment from a bound wallet, and a failed
            # usdc_deposits insert was logged and the credits granted anyway.
            from app.usdc import claim_transfer
            async with conn.transaction():
                try:
                    await conn.execute(
                        """INSERT INTO usdc_deposits
                           (tx_hash, from_address, to_did, usdc_amount, credits_granted, block_number)
                           VALUES ($1, $2, $3, $4, $5, $6)""",
                        tx_hash, from_addr, did, usdc_amount, credits, block_num,
                    )
                except asyncpg.exceptions.UniqueViolationError:
                    raise _AlreadyDeposited from None
                if not await claim_transfer(conn, tx_hash, usdc_amount):
                    # Leaving the block with an exception rolls the deposit row back.
                    raise _AlreadyRedeemed
                await conn.execute(
                    """INSERT INTO credit_balances (did, balance) VALUES ($1, $2)
                       ON CONFLICT (did) DO UPDATE SET balance = credit_balances.balance + $2""",
                    did, credits
                )
            log.info("  -> Credited %d credits to %s", credits, did)

            # MoltGraph: record payment as graph edge
            try:
                await conn.execute(
                    "INSERT INTO graph_edges (from_did, to_did, context, outcome_score, source, interaction_at)"
                    " VALUES ($1, $2, 'payment', $3, 'usdc_poll', to_timestamp($4))",
                    did, 'did:moltrust:moltguard_wallet', min(1.0, usdc_amount / 5.0), timestamp
                )
            except Exception as ge:
                log.warning("graph_edge insert skipped: %s", ge)

            return True
        except _AlreadyDeposited:
            log.info("  %s already claimed as a deposit", tx_hash[:12])
            return False
        except _AlreadyRedeemed:
            log.info("  %s already redeemed on an x402 rail — not a deposit", tx_hash[:12])
            return True
        finally:
            await conn.close()
    except ImportError:
        log.warning("asyncpg not installed, skipping DB recording")
        return False
    except Exception as e:
        log.error("DB error: %s", e)
        return False

def get_usdc_transfers(from_block, to_block):
    """Fetch USDC Transfer events TO our wallet using eth_getLogs."""
    wallet_topic = "0x" + payment_address()[2:].lower().zfill(64)
    logs = w3_client().eth.get_logs({
        "fromBlock": from_block,
        "toBlock": to_block,
        "address": USDC_CONTRACT,
        "topics": [TRANSFER_TOPIC, None, wallet_topic],
    })
    return logs

def send_telegram(text, *, channel: str = notify.MONEY, art: str):
    """Ueber notify, nicht daran vorbei.

    Bis zum 09.10.2026 baute diese Funktion ihre eigene Nutzlast und schickte
    sie selbst. Sie benutzte notify nur fuer das Gate und die Chat-ID — und
    umging damit die Drosselung und das Sendeprotokoll. Derselbe Bypass wie in
    deploy.sh: wer selbst sendet, erscheint in keiner Zeile von
    ~/selftest/telegram-sent.jsonl und wird bei Wiederholung nicht gezaehlt.
    """
    return notify.send_telegram(text, channel=channel, parse_mode="HTML", art=art)


def _detail_ablegen(detail: str) -> bool:
    from app import ablage
    return ablage.ablegen("usdc-poller-ausfall", notify.MONEY, detail, vermerk="Einzelheiten")


def melde_ausfall(was: str, detail: str) -> bool:
    """ops NOTIFY-4: a stalled poller reaches Lars once, in four lines.

    The numbers change every run (cursor, tip, distance), and a text that
    changes every run passes the throttle every run: 30 messages between
    05.11. 19:00Z and 07.11. 04:00Z. So Telegram gets a sentence that stays
    the same while the stall lasts, and the numbers go to the filing.
    """
    _detail_ablegen(detail)
    return send_telegram(
        f"\U0001f6a8 Der USDC-Zahlungseingang {was}.\n"
        "Zahlungen von Kunden werden erst gutgeschrieben, wenn er wieder laeuft.\n"
        "Schritt: einen Console-Tab bitten, den Zahlungseingang zu pruefen "
        "(Einzelheiten in der Tagesablage).",
        art="usdc-poller-ausfall")

def blockrate(spitze, *, spanne=3000):
    """Bloecke je Sekunde, an der Kette gemessen.

    Am 07.11.2026 meldete die Wache dreimal "18000 Bloecke Rueckstand, rund
    10 Stunden". Der Rueckstand war eine Stunde: die Kette hatte ihre Blockrate
    verzehnfacht, und die Umrechnung rechnete weiter mit zwei Sekunden je
    Block. Jeder dieser Laeufe endete 0,8 Sekunden spaeter mit
    `rueckstand=0 ergebnis=ok`.

    Zwei Aufrufe, und nur im Meldefall — im Normallauf kostet das nichts.
    Scheitert die Messung, gibt die Funktion None zurueck; der Aufrufer nimmt
    dann den Rueckfallwert und sagt das in der Meldung.
    """
    try:
        oben = w3_client().eth.get_block(spitze)["timestamp"]
        unten = w3_client().eth.get_block(max(spitze - spanne, 1))["timestamp"]
    except Exception as e:
        log.warning("Blockrate nicht messbar: %s", e)
        return None
    dauer = oben - unten
    if dauer <= 0:
        log.warning("Blockrate nicht messbar: Zeitspanne %s", dauer)
        return None
    return spanne / dauer


def main():
    state = load_state()

    # Even reaching the chain can fail. Unhandled, this exits with a traceback
    # into the cron log and nobody sees it.
    try:
        current_block = w3_client().eth.block_number
    except Exception as e:
        log.error("cannot reach %s: %s", rpc_host(), e)
        melde_ausfall(
            "erreicht die Base-Kette nicht",
            "\U0001f6a8 <b>USDC poller cannot reach the chain</b>\n\n"
            "<b>RPC:</b> <code>%s</code>\n<b>Error:</b> <code>%s</code>"
            % (rpc_host(), str(e)[:300]))
        return 1

    # Beim ersten Lauf eine Laufspanne zurueck. Die Blockzahl dafuer kommt aus
    # der Kette: `current_block - 1800` waren am 07.11.2026 sechs Minuten, nicht
    # eine Stunde, und was dazwischen lag, haette der Poller nie gelesen.
    if state["last_block"] == 0:
        rate = blockrate(current_block) or BLOECKE_JE_SEKUNDE
        state["last_block"] = current_block - int(LAUFABSTAND_SEKUNDEN * rate)

    from_block = state["last_block"] + 1
    to_block = current_block

    if from_block > to_block:
        log.info("No new blocks to scan")
        return 0

    lag = to_block - state["last_block"]
    if lag > LAG_ALERT_BLOCKS:
        # Hier wird nur protokolliert, nicht gemeldet. Der Abstand VOR dem Scan
        # ist der Takt des Laufs und kein Befund: am 07.11.2026 standen dort
        # dreimal 18000 Bloecke, und jeder dieser Laeufe hat sie im selben
        # Lauf gelesen. Gemeldet wird nach dem Scan, aus dem, was uebrig
        # bleibt (NOTIFY-4: was der Poller selbst aufholt, ist Ablage).
        log.info("cursor %d is %d blocks behind tip %d — wird in diesem Lauf "
                 "aufgearbeitet, Meldung entscheidet sich danach",
                 state["last_block"], lag, current_block)

    new_count = 0
    total_usdc = 0.0
    chunks_done = 0
    failed = None

    while from_block <= to_block and chunks_done < MAX_CHUNKS_PER_RUN:
        chunk_end = min(from_block + CHUNK_BLOCKS - 1, to_block)
        log.info("Scanning blocks %d to %d...", from_block, chunk_end)

        try:
            raw_logs = get_usdc_transfers(from_block, chunk_end)
        except Exception as e:
            # Do NOT advance the cursor past a range we failed to read — that
            # would mark unscanned blocks as processed and lose any payment in
            # them. The cursor stays on the last chunk that actually succeeded.
            # And the run must be loud: a silent failure reporting "0 new
            # payments" is what kept this broken from 2026-05-14 to 2026-09-03.
            failed = f"blocks {from_block}-{chunk_end}: {e}"
            log.error("getLogs failed for %s", failed)
            break

        for entry in raw_logs:
            from_addr = "0x" + _hex0x(entry["topics"][1])[-40:]
            raw_amount = int(_hex0x(entry["data"]), 16)
            usdc_amount = raw_amount / (10 ** USDC_DECIMALS)
            tx_hash = _hex0x(entry["transactionHash"])
            block_num = entry["blockNumber"]

            if is_own_address(from_addr):
                log.info("  TX: %s... | %.2f USDC from own address %s... | Block %d — not a payment",
                         tx_hash[:16], usdc_amount, from_addr[:10], block_num)
                continue

            # Get block timestamp
            try:
                block_data = w3_client().eth.get_block(block_num)
                timestamp = block_data["timestamp"]
            except Exception:
                timestamp = int(datetime.datetime.utcnow().timestamp())

            log.info("  TX: %s... | %.2f USDC from %s... | Block %d",
                     tx_hash[:16], usdc_amount, from_addr[:10], block_num)

            recorded = asyncio.run(record_to_db(
                tx_hash, from_addr, usdc_amount, block_num, timestamp
            ))

            if recorded:
                new_count += 1
                total_usdc += usdc_amount

                time_str = datetime.datetime.fromtimestamp(
                    timestamp, tz=datetime.timezone.utc
                ).strftime("%Y-%m-%d %H:%M UTC")

                send_telegram(
                    "\U0001f4b0 <b>USDC Payment Received</b>\n\n"
                    "<b>Amount:</b> %.2f USDC (%d credits)\n"
                    "<b>From:</b> <code>%s</code>\n"
                    "<b>TX:</b> <a href=\"https://basescan.org/tx/0x%s\">%s...</a>\n"
                    "<b>Time:</b> %s"
                    % (usdc_amount, int(usdc_amount * CREDITS_PER_USDC),
                       from_addr, tx_hash, tx_hash[:16], time_str), art="usdc-eingang"
                )

        state["last_block"] = chunk_end
        save_state(state)
        from_block = chunk_end + 1
        chunks_done += 1

    remaining = to_block - state["last_block"]

    if failed:
        # A failed poll is an incident, not a quiet zero. Alert, then exit
        # non-zero so cron surfaces it too.
        log.error("ABORTED after %d chunk(s): %s", chunks_done, failed)
        melde_ausfall(
            "bricht die Abfrage der Kette ab",
            "\U0001f6a8 <b>USDC poller failed</b>\n\n"
            "<b>Error:</b> <code>%s</code>\n"
            "<b>Scanned this run:</b> %d chunk(s)\n"
            "<b>Cursor:</b> %d (unchanged past the failure)\n"
            "<b>Behind tip:</b> %d blocks\n\n"
            "No blocks were marked processed beyond the last successful chunk."
            % (failed[:300], chunks_done, state["last_block"], remaining))
        log.info("Done with errors. %d new payment(s), %.2f USDC total, %d blocks behind.",
                 new_count, total_usdc, remaining)
        return 1

    # Eine Zeile je Lauf, auch bei Erfolg. Vorher nannte das Protokoll den
    # Host nur im Fehlerfall, und "x von y Aufrufen" blieb eine Frage ohne
    # Quelle — am 09.10. liessen sich 16 Fehlschlaege zaehlen und kein
    # einziger gelungener Aufruf.
    log.info("LAUF endpunkt=%s aufrufe=%d bloecke=%d cursor=%d spitze=%d "
             "rueckstand=%d ergebnis=%s",
             rpc_host(), chunks_done, chunks_done * CHUNK_BLOCKS,
             state["last_block"], current_block, remaining,
             "ok" if not failed else "abgebrochen")

    # Die Meldeklasse nach NOTIFY-4, entschieden am Ergebnis des Laufs und
    # nicht am Abstand davor. Drei Faelle:
    #   remaining == 0  -> aufgeholt, Ablage, nur diese Logzeile.
    #   remaining schrumpft -> der Poller arbeitet sich heran, Ablage.
    #   remaining bleibt oder waechst, zweiter Lauf in Folge -> Meldung mit
    #   Handlungsempfehlung. Das ist der Stillstand vom 09.10.2026, und er
    #   sieht anders aus als der Takt vom 07.11.2026.
    vorher = state.get("rueckstand_vorher")
    state["rueckstand_vorher"] = remaining
    save_state(state)

    if remaining > LAG_ALERT_BLOCKS and vorher is not None and remaining >= vorher > 0:
        rate = blockrate(current_block)
        herkunft = "gemessen" if rate else "Rueckfallwert"
        rate = rate or BLOECKE_JE_SEKUNDE
        stunden = remaining / rate / 3600
        log.warning("cursor %d bleibt %d blocks behind tip %d (~%.1f h, %s) "
                    "— vorheriger Lauf: %d",
                    state["last_block"], remaining, current_block, stunden,
                    herkunft, vorher)
        melde_ausfall(
            "holt zwei Laeufe in Folge nicht auf",
            "\u26a0\ufe0f <b>USDC-Poller holt nicht auf</b>\n\n"
            "<b>Cursor:</b> %d\n<b>Kettenspitze:</b> %d\n"
            "<b>Abstand:</b> %d Bloecke, rund %.1f Stunden (%s)\n"
            "<b>Abstand im Lauf davor:</b> %d Bloecke\n"
            "<b>Schwelle:</b> %d Bloecke (%d je Lauf x 3)\n"
            "<b>Endpunkt:</b> <code>%s</code>\n\n"
            "Zwei Laeufe in Folge ohne Fortschritt, Aufarbeitung mit %d "
            "Bloecken je Lauf reicht nicht. Zu tun: Endpunkt pruefen "
            "(Drosselung, Fenstergrenze fuer getLogs), danach "
            "<code>POLL_MAX_CHUNKS_PER_RUN</code> fuer einen Lauf anheben."
            % (state["last_block"], current_block, remaining, stunden,
               herkunft, vorher, LAG_ALERT_BLOCKS, BLOECKE_JE_LAUF, rpc_host(),
               CHUNK_BLOCKS * MAX_CHUNKS_PER_RUN))

    if remaining > 0:
        log.info("Done. %d new payment(s), %.2f USDC total. %d blocks still to scan "
                 "(run cap %d chunks) — next run continues.",
                 new_count, total_usdc, remaining, MAX_CHUNKS_PER_RUN)
    else:
        log.info("Done. %d new payment(s), %.2f USDC total. Caught up to block %d.",
                 new_count, total_usdc, state["last_block"])
    return 0

if __name__ == "__main__":
    sys.exit(main())
