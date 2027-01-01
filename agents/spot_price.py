"""A second value for a market on the price of a coin (ops MARKET-POST-MINDESTGEHALT-0101).

A reading of one Polymarket price carries no post. Where the question names a coin
and a price in dollars, Coinbase has the value to hold against it: the spot price.
Endpoint read in the documentation on 01.01.2027, no key needed:
https://docs.cdp.coinbase.com/coinbase-app/track-apis/prices.md, "Get Spot Price",
GET https://api.coinbase.com/v2/prices/:currency_pair/spot.

Any other question gives None: a price range, a market value, a company that holds
coins. An answer that cannot be read raises, and the caller has no second value.
"""
from __future__ import annotations

import re
from typing import NamedTuple

import httpx

URL = "https://api.coinbase.com/v2/prices/{pair}/spot"
COINS = {"Bitcoin": "BTC", "Ethereum": "ETH", "Solana": "SOL", "XRP": "XRP", "Dogecoin": "DOGE"}
DRIFT = 0.02      # how far the spot price may move between the two readings

_QUESTION = re.compile(
    rf"^Will (?:the price of )?({'|'.join(COINS)}) "
    r"(?:reach|hit|dip to|drop to|fall to|be (?:above|below|greater than|less than)) "
    r"\$(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?([kK])?(?=\s|\?|$)")


class Spot(NamedTuple):
    coin: str
    price: float
    asked: float      # the price in the question
    link: str


def _read(url: str) -> float:
    r = httpx.get(url, timeout=20)
    r.raise_for_status()
    data = r.json()["data"]
    price = float(data["amount"])
    if data["currency"] != "USD" or not 0 < price < float("inf"):
        raise ValueError("no price in US dollars")
    return price


def find(question: str) -> Spot | None:
    """The spot price for a question on the price of a coin, else None."""
    asks = _QUESTION.match(question)
    if not asks:
        return None
    coin, whole, rest, thousand = asks.groups()
    asked = float(whole.replace(",", "") + (rest or "")) * (1000 if thousand else 1)
    if not asked:
        return None
    url = URL.format(pair=f"{COINS[coin]}-USD")
    return Spot(coin, _read(url), asked, url)


def dollars(value: float) -> str:
    return f"{value:,.2f}" if value >= 10 else f"{value:,.4f}"


def sentence(spot: Spot) -> str:
    off = (spot.price / spot.asked - 1) * 100
    return (f"Coinbase quoted {spot.coin} at {dollars(spot.price)} US dollars at the same time, {abs(off):.1f}% "
            f"{'below' if off < 0 else 'above'} the {dollars(spot.asked)} US dollars in the question.")


def problem(spot: Spot) -> str | None:
    """The second look, right before the draft goes to Lars."""
    try:
        now = _read(spot.link)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        return f"Coinbase not readable ({type(e).__name__})"
    if abs(now / spot.price - 1) > DRIFT:
        return f"the spot price moved from {dollars(spot.price)} to {dollars(now)} since the reading"
    return None
