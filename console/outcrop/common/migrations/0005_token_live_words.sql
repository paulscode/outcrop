-- Show its words live in the console (internal plan §3.1, D1): the console's Overview shows this token's requests'
-- thinking and answers as they are written, to signed-in console sessions only, and keeps none of it.  Off by default;
-- the console's own token (kind 'console') always shows, as the owner's own chat.
ALTER TABLE tokens ADD COLUMN live_words INTEGER NOT NULL DEFAULT 0;
