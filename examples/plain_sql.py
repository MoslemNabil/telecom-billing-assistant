"""Talking to a database the plain way: Python's built-in sqlite3, and SQL written by hand.

    uv run python examples/plain_sql.py

The database lives in memory, so nothing is saved: it's only for trying things.
"""
import sqlite3

connection = sqlite3.connect(":memory:")

connection.execute("""
    CREATE TABLE customers (
        id             INTEGER PRIMARY KEY,
        full_name      TEXT    NOT NULL,
        plan_code      TEXT    NOT NULL,
        monthly_fee_egp INTEGER NOT NULL CHECK (monthly_fee_egp > 0)
    )
""")

connection.execute(
    "INSERT INTO customers (id, full_name, plan_code, monthly_fee_egp) VALUES (?, ?, ?, ?)",
    (1, "Nora Ahmed", "FIBER-200", 500),
)
connection.execute(
    "INSERT INTO customers (id, full_name, plan_code, monthly_fee_egp) VALUES (?, ?, ?, ?)",
    (2, "Karim Hassan", "FIBER-500", 600),
)
connection.commit()

for row in connection.execute("SELECT id, full_name, plan_code, monthly_fee_egp FROM customers"):
    print(row)

try:
    connection.execute(
        "INSERT INTO customers (id, full_name, plan_code, monthly_fee_egp) VALUES (?, ?, ?, ?)",
        (3, "Test Customer", "FIBER-100", 0),
    )
except sqlite3.IntegrityError as error:
    print("Refused:", error)
