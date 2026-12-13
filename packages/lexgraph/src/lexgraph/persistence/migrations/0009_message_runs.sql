-- LEX-010: a chat message names the run it started. A run is started from at most one
-- message, so the chat never presents one run as the result of two requests.
CREATE UNIQUE INDEX conversation_messages_run ON conversation_messages (run_id)
    WHERE run_id IS NOT NULL;
