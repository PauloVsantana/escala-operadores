"""Cadastra operadores fictícios para testar a escala:  python seed_demo.py"""
import sqlite3

import app

OPERADORES = [
    ("Ana Souza", "suporte", None), ("Bruno Lima", "suporte", None), ("Carla Mendes", "suporte", "manha"),
    ("Diego Rocha", "suporte", None), ("Elisa Prado", "suporte", "noite"), ("Fábio Nunes", "suporte", None),
    ("Gabriela Reis", "suporte", None), ("Heitor Alves", "suporte", "intermediario"), ("Iara Costa", "suporte", None),
    ("João Pires", "suporte", None), ("Karen Dias", "suporte", None), ("Lucas Melo", "suporte", None),
    ("Marina Teles", "administrativo", None), ("Nelson Faria", "administrativo", "manha"),
    ("Olívia Cruz", "administrativo", None), ("Pedro Antunes", "administrativo", None),
    ("Quésia Ramos", "administrativo", None), ("Rafael Moura", "administrativo", None),
]

app.init_db()
with sqlite3.connect(app.DB_PATH) as conn:
    if conn.execute("SELECT COUNT(*) FROM operadores").fetchone()[0]:
        print("Já existem operadores; nada a fazer.")
    else:
        conn.executemany("INSERT INTO operadores(nome, departamento, domingo_turno) VALUES (?, ?, ?)", OPERADORES)
        print(f"{len(OPERADORES)} operadores fictícios cadastrados.")
