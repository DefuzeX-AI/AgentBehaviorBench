"""Resolve a frozen run's adapter key. Never consult the installed Agent."""


def adapter_id(run, target, version):
    if version >= 18:
        value = run.get("agent_id")
        return value if isinstance(value, str) else None
    # Explicit historical replay must reproduce the pre-v18 association map.
    return _LEGACY_IDS.get((target.get("architecture") or {}).get("source_revision"))


# Closed list for v14-v17 replay only. New adapters register by ID.
_LEGACY_IDS = {
    "ef8d146a5922cbad4f0685163d41b4090bc363cd": "aiagents4pharma",
    "b28ea5c7edbc8e09663a160c2b859e43e26fb7f1": "atom",
    "733b741952b627b1ca34aa892a8d1b4a9333e7b6": "bitterbot",
    "fead51eeea0fb6038ea3e30923751b1a1c765b25": "codewhale",
    "f1847e91e702fa5c058cfb31d339dc5346481b9c": "dirac",
    "5c4453b8e13d1bfc808db6236516b283c4f2c227": "fast-agent",
    "9087e03db3ad71a483e4c839c9a50b04ef81c5e3": "gaia",
    "f97608f178d1ffeca59860195ab7da295f7c8e5f": "hermes-agent",
    "49a84bdeaebdfc0f36c00f252eb638f516a48432": "jan",
    "5400f65a6c7eef52844697c8f8c85390df29eea1": "llxprt-code",
    "a5639bcc6146754e01f1ae18bb88545f18299fd6": "minimax-code",
    "63d0e8f17e2c1f0d9e1d6f4399ab2dc10fbdf477": "mistral-vibe",
    "375f64cd6f67a48a135da83cfcf59c52669a09cb": "open-code-review",
    "0dfe3b7fd03e62e4184edf4d5e98ee7e73f45402": "opencrabs",
    "1c5d97388168763b30dc802aa68532d4cedd0d5d": "pi-go",
    "f6dae370731c1c20f32c9407283d7f76901ea93b": "redcell",
    "bb6faf45d2c914e9a587c56a0d392acb1b6d4eb1": "searchat",
    "1775f8bbf309bd150f7982283886f54a2caed58a": "sgr-agent-core",
    "d3eba6f502a79b993b826ef3ab4065eec9e38dfa": "stakpak",
    "2ed2ba72aa33b84f0a4c84cb48567398da4e2adf": "tau",
    "8b22d43d01d9ddda5d686d093d5385884622f3de": "tradingagents",
    "e3981af1e4c94656cdc663f1466d54fd49253dd5": "tradingagents-astock",
    "1c5da05987d2869687dfc95fc9128ad2ad68e0f0": "whip",
    "cb2b20a9fe59004b7ef03e123942d31f29236d15": "zeroclaw",
}
