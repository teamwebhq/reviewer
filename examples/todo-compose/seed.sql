CREATE TABLE IF NOT EXISTS todos (id serial PRIMARY KEY, title text NOT NULL);
TRUNCATE todos;
INSERT INTO todos (title) VALUES ('Write the plan'), ('Test the sandbox'), ('Review a PR');
