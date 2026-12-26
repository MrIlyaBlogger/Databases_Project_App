ALTER TABLE orders ADD COLUMN note text;
ALTER TABLE orders ADD CONSTRAINT order_note_length CHECK (char_length(note) <= 500);
