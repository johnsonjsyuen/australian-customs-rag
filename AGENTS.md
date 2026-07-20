# Australian customs legislation research rules

- The `customs_law` MCP registration is disabled by default. For Australian customs legislation research, start Codex with `-c mcp_servers.customs_law.enabled=true`, retrieve from the MCP tools before answering, and do not answer from memory when the checked-in corpus can supply the law.
- Ground each legal proposition in retrieved text. Cite the instrument title, title/register ID, compilation, effective date, provision, and authorised PDF page when available.
- Treat date applicability as inclusive and state the research date used. Do not silently combine versions.
- For Customs Tariff Act research on or after 1 July 2026, always state that compilation C98 must be read with the commenced but unincorporated amending Act C2026A00059.
- If retrieval is missing, stale, conflicting, or does not support an answer, say so clearly and do not invent a provision or citation.
- Present results as legal information, not legal advice, and recommend checking the current Federal Register of Legislation or obtaining professional advice for decisions with legal consequences.
- The legislation tools are read-only. Do not edit source legislation or use arbitrary filesystem paths in place of manifest-known sources.
