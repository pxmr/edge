\set ON_ERROR_STOP on
\pset pager off

SET statement_timeout = '10min';

BEGIN;

DO $$
DECLARE
  cutoff timestamptz := now() - interval '12 months';
  deleted bigint;
  max_events bigint := 500000;
  max_sessions bigint := 200000;
  max_session_data bigint := 500000;
  max_event_data bigint := 500000;
  max_heatmap_events bigint := 500000;
  max_revenues bigint := 100000;
  max_session_replays bigint := 20000;
BEGIN
  DELETE FROM event_data WHERE created_at < cutoff;
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'event_data: %', deleted;

  DELETE FROM session_data WHERE created_at < cutoff;
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'session_data: %', deleted;

  DELETE FROM heatmap_event WHERE created_at < cutoff;
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'heatmap_event: %', deleted;

  DELETE FROM revenue WHERE created_at < cutoff;
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'revenue: %', deleted;

  DELETE FROM session_replay WHERE created_at < cutoff;
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'session_replay: %', deleted;

  DELETE FROM session_replay_saved WHERE created_at < cutoff;
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'session_replay_saved: %', deleted;

  DELETE FROM session_link WHERE created_at < cutoff;
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'session_link: %', deleted;

  DELETE FROM website_event WHERE created_at < cutoff;
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'website_event: %', deleted;

  DELETE FROM session WHERE created_at < cutoff;
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'session: %', deleted;

  -- Hard row-count caps keep the database bounded even under a flood of
  -- new events between age-based runs. Delete the oldest rows past each cap.
  DELETE FROM event_data
  WHERE ctid IN (
    SELECT ctid FROM event_data ORDER BY created_at DESC NULLS LAST OFFSET max_event_data
  );
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'event_data over cap: %', deleted;

  DELETE FROM session_data
  WHERE ctid IN (
    SELECT ctid FROM session_data ORDER BY created_at DESC NULLS LAST OFFSET max_session_data
  );
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'session_data over cap: %', deleted;

  DELETE FROM heatmap_event
  WHERE ctid IN (
    SELECT ctid FROM heatmap_event ORDER BY created_at DESC NULLS LAST OFFSET max_heatmap_events
  );
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'heatmap_event over cap: %', deleted;

  DELETE FROM revenue
  WHERE ctid IN (
    SELECT ctid FROM revenue ORDER BY created_at DESC NULLS LAST OFFSET max_revenues
  );
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'revenue over cap: %', deleted;

  DELETE FROM session_replay
  WHERE ctid IN (
    SELECT ctid FROM session_replay ORDER BY created_at DESC NULLS LAST OFFSET max_session_replays
  );
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'session_replay over cap: %', deleted;

  DELETE FROM website_event
  WHERE ctid IN (
    SELECT ctid FROM website_event ORDER BY created_at DESC NULLS LAST OFFSET max_events
  );
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'website_event over cap: %', deleted;

  DELETE FROM session
  WHERE ctid IN (
    SELECT ctid FROM session ORDER BY created_at DESC NULLS LAST OFFSET max_sessions
  );
  GET DIAGNOSTICS deleted = ROW_COUNT;
  RAISE NOTICE 'session over cap: %', deleted;
END $$;

COMMIT;

VACUUM (ANALYZE) website_event, session, session_data, event_data,
  heatmap_event, revenue, session_replay;
