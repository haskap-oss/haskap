# adapters/hermes_agent_adapter/history_schema.py
# Purpose: What Hermes Agent itself makes in its session history beside the rows (its triggers, indexes, views and search
#   index), each by the SHA-256 (its first half) of the text SQLite stores of it. A run writes in that file as it likes,
#   and what is not in this list is not kept (sessions.py): a trigger or a view could keep whoever opens the file
#   busy for ever. Hermes makes what is missing again, and its search index with it, as it opens the file.
#   When its pinned version changes, those of the new one are added: tests/entries/test_hermes_agent_history.py says
#   which. (Those of an earlier one may stay: the homes hold them.)
# Used by: adapters/hermes_agent_adapter/sessions.py. Standard library only.

from __future__ import annotations

import hashlib

_LIST = """
    idx_messages_active_null 370df6e39e1d03a6570d0c05894336db
    idx_messages_assistant_calls_by_session 7a6bcae049b0fd0061d51621bb47b3b1
    idx_messages_display_backfill f900aa6b2b1fdd1af22ba55930de3798
    idx_messages_display_identity 46cbd5dbb1f3b56ba8e8132518fc7bf7
    idx_messages_display_page dc63a054c37d9ac6b58b8bcccd811569
    idx_messages_platform_msg_id fb010ac58133ae81d9a30e0e7ebdc207
    idx_messages_session c0c549078b6009a2529475ffa212f72a
    idx_messages_session_active 10fd5ff7d34a817c4b7869dd4cb0548a
    idx_messages_session_id a0aeed5100fb384447cf64259d5f2e38
    idx_messages_session_uid d6ed82a53f1c4570a8b1a1f393a96ea2
    idx_session_model_usage_model 7e528c9d32eefa8f7859a205ef2e8f0d
    idx_session_model_usage_session 371b485c5f08427b1d99c93f307f3a52
    idx_sessions_effective_activity 693f94a8961efdfa2b5aa33e1d71f894
    idx_sessions_gateway_peer eed77850d2d878b58b351dc31a8e6432
    idx_sessions_handoff_state 39b49982efb110b551418c6dd88524f3
    idx_sessions_local_created_started b9a231082ea0a9d1da492748a18f4dda
    idx_sessions_parent 1f40e4e583323594fa5ef2541684e6a6
    idx_sessions_session_key 38fb7154bcf33d32f70ae97d7da11f40
    idx_sessions_source b4de3d62588e9d4a4a9a3bdcc75a33c9
    idx_sessions_source_id a3e3d60733351cc824a4546ca257a05b
    idx_sessions_started f360c4a7f743586c85a7571b634a30d4
    idx_sessions_system_prompt_hash f2c163874dfb4801978d1c2e4bd7f29d
    idx_sessions_title_unique d75d8780be7e382a2192c87b35b2783c
    idx_sessions_tool_names 502b5594197d771f27fc63ab288efe11
    messages_display_identity_delete 1aaacb06477872f0872e24f1c11791a5
    messages_display_identity_update f24bfe8c18568d6ec7c3aa97b156e7dc
    messages_display_order_insert 3e335718872dc436cef9d0d0622eb72a
    messages_display_revision_update 07334df4878b35d38fa98165a55715f0
    messages_display_visibility_update dd3d5f963fce772c2a8c0170d77189e0
    messages_fts 4f69bf6cca6aded936f733253e22f827
    messages_fts_config 3cc4ead7fb49f1f702aa4216d7ca04f4
    messages_fts_data ba1aeecddfed1e829bb0a2d3f6a3502d
    messages_fts_delete ac493b545afc9fce32b14143e6611fd5
    messages_fts_docsize 656e7cc830cf2fd20b43ff1a24da88d9
    messages_fts_idx 833b422acd8ec56b59932fb71427adab
    messages_fts_insert a05a164ca55fd3d325052e310ba288a1
    messages_fts_src 7f7f45bb86b125079d573e20b0726932
    messages_fts_trigram 441b2ca0737021d1fe463f1a3d115fa5
    messages_fts_trigram_config 8951ea02a0cc92214e975e93ada53bb3
    messages_fts_trigram_data 4dad8b58fd8dd38a8f42fd0992aedc1b
    messages_fts_trigram_delete faedec0834f08ecbc00e7e5b12c0bfa5
    messages_fts_trigram_docsize ebd01179364f026740e1f04a234a247b
    messages_fts_trigram_idx 83e75826bde8d72fdd37b7a33410a40b
    messages_fts_trigram_insert cff330430682eaa1427a5b8f26324458
    messages_fts_trigram_src d1a2680aa14b634e8a64abb0241fb03c
    messages_fts_trigram_update d2af69e120aac1db1d2a46833e322831
    messages_fts_update 39b31c6e2e51c3d517074fea66d9bea1
    messages_message_uid_insert d6c504bde12f5ed9bdda83fa156de0a5
    messages_transcript_revision_update 81d4c4e9c19acc6a8a93e365018ae659
    sessions_runtime_ledger_delete_guard 47385fda669448e67a49ff5532947946
"""
OWN = {tuple(line.split()) for line in _LIST.split("\n") if line.strip()}


# Returns: Whether ``sql``, the text stored of ``name``, is Hermes Agent's own.
def own(name: str, sql: str | None) -> bool:
    return (name, hashlib.sha256(str(sql).encode("utf-8", "surrogatepass")).hexdigest()[:32]) in OWN
