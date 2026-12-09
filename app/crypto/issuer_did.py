"""The issuer DID document of did:web:api.moltrust.ch.

Moved out of app/main.py in ops PQC-LIVE-W2 so that the credential verifier
(app/credentials.py) reads the ML-DSA key from the same document the issuer
publishes at /.well-known/did.json, instead of from its own environment.
"""
from app.crypto import dilithium

_DID_BASE = "did:web:api.moltrust.ch"

# Treaty Agents principal key (ML-DSA-87, JWK kty AKP), wording from the Treaty
# Agents key step of 09.12.2026 (ops DID-PRINCIPAL-1209). Listed under
# assertionMethod only. app/crypto/hybrid.py accepts our own credential proofs
# only from #key-ed25519, #key-1 and #key-dilithium, so this key never verifies
# a MolTrust credential.
PRINCIPAL_PUB = (
    "k1pXecHh0Y8AlfzHt8ItYR5cXmaDerZSTBTtCrkGyWeuYhLtIFVcELB7AiGqyXOC74JTOtfL"
    "cZjocvDgTnjz3eLR2G0C3OcuyA_9FDhISY4D9LRT2GUbuXr5jiEkCyPeEFujbn9P3u2gGwb1"
    "5LifdQSgCgoVlX6CLVcAdR1O-fODZlnVJcS51x9JKnX7drUuyqH83SFOFWWxH2HJDzT6Qs6E"
    "F7I3MGeObs4bXaGUHCbUy1_A9Uim9PWrtKEDfPjoga3L3MYSP6VjAaMBZMzjwwY6helcPFSn"
    "okITRWJJwSSHkd1UPTuU302bM5QjpnbcEoPOpMPJNtX4ikDTYbObjTBI0WZmb2ZPfeP9xsYa"
    "Vi9eOBDMTcheWjBqhAzBX2Obzmyq5OMJbW7rXq899EhxSOTTbH91obZdBZax9m64bFhCU6Zh"
    "YwWbbjc1QZHW5612hGDwgAcOzbHf3LD_bSi0_9aQCikjm9zrOQxHPjRk2xr6udFW794p7pBb"
    "CAqrUBt72lXn-HXioEVqtV8hcRDCq24iz4wY7PyiRWsaMH7f7-ED-CdSolc1zPxpmayXPggX"
    "DMl2LFrZeSxMeq5y6kOUttFu_v3Q0saHAMG2FDTeqesM83L_rV8KvMLjssPsm3ePfG3Ii30d"
    "SiGY0h50oIiPnJcT86oTw81-2PqjCjQptcqQ1blkApL6ZTJQRts-KuoMfsRSpMg9zgBNigQs"
    "T8wEfCTnX5DO-lAkx4-mEkR7sm-vCzR88e1mFxsv7HSqfdC-XRjiHxAen7F2_4AerFyzLeZV"
    "mjvr_WZu7BqpmUkF2vVoVI-SaE8HLdBa4fuGkKT4rJzQr2994t6AodNo5m0lsBRqyWfYWZgE"
    "_lt_eC05nqinKeufmmdwbdsJkjCuHcyATKcMXDq5S1lCg5him50DwxD979B58B1t5NiFcM4C"
    "zd3dKJd-Jxp7KGVi_M9aCNrXpugnhKnuLD7pJEeyV5z0kQ2Ty1nJFYNFM2IjiavP5OcaaO4l"
    "GuHj6eGCZzhlpG9p2ao6qUCL55XEgYMvJ_zkmkBzTQIM-CkMQ-P96PAjlaaj1lB8IZitKquW"
    "2_HK0KE1jWNQjPnPoTOppfei9rJKfowjeGNmgHd9Wox1dYp217drqPHj3HlkyED0dHhptQri"
    "qxTfnr8WtiQICYSAS1MWGInLjrqBgdmjaVWJFmtLKw7KGoswgIpw0EMKjSmLtqSs8JG-WEtI"
    "Y6wsTBqtUdvoVvUgKnFJwvdPd3GfZD1CXGjSOliBsTw9aRADv0W__SsGsUflal7mawSw1j0X"
    "sBjaw77yr8yy4xqbwLoF1yEDEQm1qxv33EeCBk-4W_GdIXwe80_aPMtqWqjhWqssmMlbMyub"
    "ZPkwkt4PSC5dvtjl-GZp_KZMdztr6f-utRFqliMroMPE1EvdvmcHLeu9pErMpZjufRCr1dCK"
    "kX6UUcmPpk1I6XjVcWUqF56GPe5O5kZf3qQSBaGaWzBhw1SR1FzjRszuYi_gLM1UY3QQJ4BA"
    "d-rCAU3Xss_Z12sEijKqdqfy7w4vCr7EA78mob72InCykRRknoWkoz5dTLoaBtjjKnf9tOhm"
    "53DfnjbmeImCHYr7Mz6Uf0wexWHiIfrqFDMq-iOocS4ij71PspW6xjYODm0LDQjBqbA12TMB"
    "C2Tw5AOE-fo08QCh3zh-lvp1-3q2sp8zbraAzECa4E0WPr5X9cWvrdWKBtfStzuHSanzdPmz"
    "BrxqgVZwAImp6EH4yAzdllV6iWmYKlnAsGMKXhiHKD0xeDzhducScZSnBXTFcTPDR8xu674r"
    "YZa2HmIey0XJ2Kt8eKqNnjLgnSqLYfT4dfV2y9r5NrDzencpKAdE8l5MpMH7JSqHciWypmhL"
    "o6XQxsg1EShl4M34mhPSWEUoWASq0fPg7I3SqtOiBVL2_dD1mrWez46KGmdxkba9M44JGuwW"
    "poujFwdo9IwrIliq6ho0pwYtoIWux3IHk_2N5FJ4H_NPGXvZn2UkCqTLngElRo-iw9Bhbj9E"
    "TWtSSh1rmxG9inkWAMSPpnW7OPrW4iuomRWiZUEYkOrrQJRKy3cQo54PkWdqZuyexxBIXgYP"
    "abv1N4P0QTmhZZIr56W3aKgan38E2X-PVQM4r0Zl_3UDf6rzVSU_kRFl3aO3kMskSItG5ttq"
    "hnLq653KLzfVdltCwSamb0l9sQjwuk9H07yWVjzfE70A10dvV5l0PaGjnFsl1lZWlD1L4yzb"
    "rBMfQ1SWBe-uLMEar5M0EVvs6yv435mhJ1mZOs5or5Oq9BTWtcP-zkDwQNevbKLrHNBAl8fi"
    "ct_z-82kI1fi7rSD2gomWxOVe1lbyevuy7X98tBWat5wPk0hxDgdC5VRCITJqaRvceqkQVid"
    "jltTJ5DxjbDROB5jtknXzCdRP1Jwe2cWPpgE9cLvdAYQxJ_jEfOg9F01tJ5w-nD1xZq5s3lw"
    "YHz-PgiDlXnso59QKhzjCEUbJHjAXKyGJSy1uzpEIqrSEEbD-7Rdv7RRdDI3FoT1RA8C1Wnb"
    "hh9K8AEl6VPUUr-w6GxeX0t0xkqATKpLGofXDLkIIM9LnFg881Hi1exhiYVczUwTkNsQBqdR"
    "7j0kICFlhbs9EOzv0ZCjPYU1Ip-WKlvSf7RkpWAew9mjoGut02j7PxNj6UPU6y3DSAPxFOKy"
    "5lllJblIApkQHQtUrm3FIUCyBTENtRDtJP8ziDkyhqbwCHo5rgTtg4_Qk97MtYhvmqnOTGJs"
    "Cplki4n1etT3EV-wRooZQgPg4Icxg4qIH3oGrNXlqhdzQLW_GTxhp_ApgStF_8LL533lk2CS"
    "eTo_cw_w17JYpo-WI59dIcwTbsVcGM7lRar3jgHjJwatcBZPWWkB8382lX_hySNELikxh887"
    "2Fyb9le59bvVxikHbWbhoHhH56u0Vv2hIMKYv_aTZT-a0n1KstW-FjRpeMRx8VKqgnNZSG_2"
    "HGS12b3tsW9ZzJ-MU0HncPlxuke-8UCW6gCtcnJTjZ8vT5HQNVJGRI1KqviLOvz0i-1Rm_6H"
    "-Mqjn-8kKBe0kRs7UyKzBlxdc3L_Xu4_freYpGvj4uNp1JwH740F9y4A1UO5jYxB7YabYkV5"
    "vAjAIySFij0AGgIB9HVYINQy7F9hkTrHhErwl5-ffy3QAvgjGg-ULt_s8xc3FnMUEfLLzHu6"
    "SuVnACz7k6fXEsabtoKPfzkfcG0UmKazVgofHG-ZoV_lmAzHpg4hwBS45vqBTonwlxiNFJZe"
    "DravfCtpY91PGgi6N4jVhmV3hYRADavOWz1HQXABCBvoMBSsFNGCo3_RRVFjwhef8so7Hn47"
    "ehACgUsbwvtrknY4soPXBi7QvyCpUH8oiaE-5r8lm5kr2adZyFCHCo-4DHFqzoBqAWTF2M_k"
    "rGmTmLQafQkHFMGXqxvC_JUjI5M-_xjRDXbTOb6uRuki5CvVKHqmuEU_7QTV6SMc-2cDQyow"
)
PRINCIPAL_VERIFICATION_METHOD = {
    "id": f"{_DID_BASE}#principal",
    "type": "JsonWebKey",
    "controller": _DID_BASE,
    "publicKeyJwk": {
        "alg": "ML-DSA-87",
        "kty": "AKP",
        "pub": PRINCIPAL_PUB,
    },
}


def build_issuer_did_document() -> dict:
    """Build the issuer DID document, adding the ML-DSA-65 key if configured.

    Describes the platform issuer (api.moltrust.ch); served at
    /.well-known/did.json (app/main.py, which also has the per-agent
    _build_did_document(row)). The ML-DSA key is published as soon as its
    public half is configured; the private half is a signing matter only.
    """

    contexts = [
        "https://www.w3.org/ns/did/v1",
        "https://w3id.org/security/suites/ed25519-2020/v1",
    ]
    # Primary Ed25519 key (new canonical id) + legacy #key-1 alias for
    # verifiers that still resolve the old id.
    verification_methods = [
        {
            "id": f"{_DID_BASE}#key-ed25519",
            "type": "Ed25519VerificationKey2020",
            "controller": _DID_BASE,
            "publicKeyMultibase": "z6MktwcfvxeKmXstWpyEr9wJkJE2xzzkpBkdCSghdvCzrqDC",
        },
        {
            "id": f"{_DID_BASE}#key-1",
            "type": "Ed25519VerificationKey2020",
            "controller": _DID_BASE,
            "publicKeyMultibase": "z6MktwcfvxeKmXstWpyEr9wJkJE2xzzkpBkdCSghdvCzrqDC",
        },
    ]
    verification_methods.append(dict(PRINCIPAL_VERIFICATION_METHOD,
                                     publicKeyJwk=dict(PRINCIPAL_VERIFICATION_METHOD["publicKeyJwk"])))
    auth_methods = [f"{_DID_BASE}#key-ed25519", f"{_DID_BASE}#key-1"]
    assertion_methods = [f"{_DID_BASE}#key-ed25519", f"{_DID_BASE}#key-1", f"{_DID_BASE}#principal"]

    dil_pk = dilithium.public_key_hex_from_env()
    if dil_pk:
        # No @context entry for the ML-DSA key: the URL used here until
        # 06.12.2026 (w3id.org/security/suites/dilithium-2026/v1) answers 404,
        # and a JSON-LD processor that fetches contexts would fail on the
        # whole document. A context URL is published before it is used.
        verification_methods.append({
            "id": f"{_DID_BASE}#key-dilithium",
            "type": "DilithiumVerificationKey2026",
            "controller": _DID_BASE,
            "publicKeyHex": dil_pk,
        })
        auth_methods.append(f"{_DID_BASE}#key-dilithium")
        assertion_methods.append(f"{_DID_BASE}#key-dilithium")

    return {
        "@context": contexts,
        "id": _DID_BASE,
        "controller": _DID_BASE,
        "verificationMethod": verification_methods,
        "authentication": auth_methods,
        "assertionMethod": assertion_methods,
        "service": [
            {
                "id": f"{_DID_BASE}#trust-api",
                "type": "TrustLayer",
                "serviceEndpoint": "https://api.moltrust.ch",
            },
            {
                "id": f"{_DID_BASE}#identity",
                "type": "AgentIdentity",
                "serviceEndpoint": "https://api.moltrust.ch/identity",
            },
            {
                "id": f"{_DID_BASE}#reputation",
                "type": "ReputationService",
                # Map form (DID Core §5.4), fixed URIs only. The bare
                # /reputation it named until 16.10.2026 is no route and drew
                # an hourly 404 from our own artefact check (ops AR-404-1);
                # /reputation/query/{did} is a template, not a URI.
                "serviceEndpoint": {
                    "rate": "https://api.moltrust.ch/reputation/rate",
                    "batchSync": "https://api.moltrust.ch/reputation/batch-sync",
                },
            },
        ],
    }
