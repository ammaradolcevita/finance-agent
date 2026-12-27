-- 009: "Recently deleted". A record I delete IN THE APP can be restored for 7 days; after that it is erased.
-- This migration itself erases nothing: every existing record gets trashed_at = NULL, and NULL is never erased.
--
--   status = 'void'     (exists) the record no longer counts anywhere.
--   trashed_at          NEW: when I pressed Delete in the app. Only these records are erased later.
--                       A record cancelled through the chat has NULL here and is kept.
--   purge_trash()       NEW: the ONLY way to erase. It takes no parameters, so a caller can't choose what goes.
--
-- The server's role (finance_app) still has no DELETE right. It may only call purge_trash().
--
-- Run as the owner, first on the practice branch, then on production (after a backup):
--   uv run --env-file .env python -m app.admin backup
--   uv run --env-file .env python -m app.admin migrate

-- 1. When was it deleted in the app ---------------------------------------------------------------
ALTER TABLE transactions
  ADD COLUMN trashed_at TIMESTAMPTZ,
  ADD CONSTRAINT transactions_trashed_is_void CHECK (trashed_at IS NULL OR status = 'void');
CREATE INDEX transactions_trashed_idx ON transactions (trashed_at) WHERE trashed_at IS NOT NULL;

-- 2. The database keeps the clock -------------------------------------------------------------------
-- The server may ask to put a record in the trash, but it can't choose the date: otherwise a bug could
-- write "deleted 8 days ago" and the record would be erased at once.
CREATE FUNCTION guard_trashed_at() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  IF NEW.status = 'active' THEN
    NEW.trashed_at := NULL;                 -- restored: out of the trash, the 7 days start again next time
  ELSIF NEW.trashed_at IS NOT NULL THEN
    IF TG_OP = 'UPDATE' AND OLD.trashed_at IS NOT NULL THEN
      NEW.trashed_at := OLD.trashed_at;     -- already in the trash: the date can't be moved
    ELSE
      NEW.trashed_at := now();              -- just deleted: always the real time
    END IF;
  END IF;
  RETURN NEW;
END $$;

CREATE TRIGGER transactions_guard_trashed_at
  BEFORE INSERT OR UPDATE ON transactions
  FOR EACH ROW EXECUTE FUNCTION guard_trashed_at();

-- 3. Erase what has been in the trash for more than 7 days -------------------------------------------
-- SECURITY DEFINER = runs with the owner's rights, whoever calls it (like a cleaner with a key to one room).
-- Returns how many records were erased.
CREATE FUNCTION purge_trash() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
  gone BIGINT[];
BEGIN
  -- FOR UPDATE: a restore at the same moment either wins (the record stays) or waits, never half of each
  SELECT array_agg(id) INTO gone FROM (
    SELECT id FROM public.transactions
    WHERE status = 'void' AND trashed_at < now() - interval '7 days'
    FOR UPDATE SKIP LOCKED
  ) old_trash;
  IF gone IS NULL THEN
    RETURN 0;
  END IF;

  UPDATE public.planned_payments SET last_transaction_id = NULL WHERE last_transaction_id = ANY (gone);
  DELETE FROM public.items WHERE transaction_id = ANY (gone);
  DELETE FROM public.change_log WHERE entity = 'transaction' AND entity_id = ANY (gone);
  DELETE FROM public.transactions WHERE id = ANY (gone);
  -- Drafts need nothing here: the server empties a draft itself as soon as it is saved, replaced or expired.

  RETURN cardinality(gone);
END $$;

-- 4. Who may call it: only the server's role. Not the role that runs the agent's SQL questions. --------
REVOKE ALL ON FUNCTION purge_trash() FROM PUBLIC;
REVOKE ALL ON FUNCTION guard_trashed_at() FROM PUBLIC;
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'finance_app') THEN
    GRANT EXECUTE ON FUNCTION purge_trash() TO finance_app;
  END IF;
END $$;
