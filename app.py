from flask import (
    Flask, render_template, request, redirect, url_for, send_file,
    flash, session
)
import pandas as pd
import sqlite3, calendar, holidays, os, json
from datetime import datetime, date
from io import BytesIO
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("APP_SECRET_KEY") or os.urandom(32)  # defina APP_SECRET_KEY em produção
DB_PATH = os.environ.get("DB_PATH", "operadores.db")


# ===== Regras de domingo =====
MIN_DOMINGO = {"suporte": 6, "administrativo": 4}
MIN_TURNOS = { 
    "suporte": {"manha": 2, "intermediario": 2, "noite": 2}, 
    "administrativo": {"manha": 1, "intermediario": 1, "intermediario2": 1, "noite": 1}
}
TURNOS_LABEL = {
    "manha": "Manhã (08:00–14:00)",
    "intermediario": "Intermediário (10:00–16:00)",
    "intermediario2": "Intermediário 2 (14:00–20:00)",
    "noite": "Noite (16:00–22:00)",
}

# =====================================================================
# DB + MIGRAÇÕES
# =====================================================================
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS operadores(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL,
            departamento TEXT NOT NULL CHECK(departamento IN ('administrativo','suporte')),
            fixo_domingo INTEGER DEFAULT 0
        )
    """)
    cur.execute("PRAGMA table_info(operadores)")
    cols = {r[1] for r in cur.fetchall()}
    if "domingo_turno" not in cols:
        cur.execute("ALTER TABLE operadores ADD COLUMN domingo_turno TEXT NULL")

    cur.execute("""
        CREATE TABLE IF NOT EXISTS feriados_extra(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            data TEXT NOT NULL,   -- YYYY-MM-DD
            nome TEXT NOT NULL,
            escopo TEXT NOT NULL CHECK(escopo IN ('municipal','estadual'))
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS schedule_overrides(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            operador_id INTEGER NOT NULL,
            data TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN('TRABALHA','FOLGA')),
            domingo_turno TEXT NULL,
            note TEXT NULL,
            created_at TEXT NOT NULL DEFAULT(datetime('now')),
            FOREIGN KEY(operador_id) REFERENCES operadores(id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS usuarios(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL UNIQUE,
            senha_hash TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT(datetime('now'))
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS audit_log(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL DEFAULT(datetime('now')),
            usuario TEXT,
            action TEXT NOT NULL,
            details TEXT
        )
    """)

    cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_operadores_nome_unique ON operadores(lower(nome))")

    cur.execute("""
        CREATE TABLE IF NOT EXISTS folgas_administrativas(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            operador_id INTEGER NOT NULL,
            data TEXT NOT NULL,
            tipo TEXT NOT NULL CHECK(tipo IN ('abono','banco')),
            lancado_dp INTEGER DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT(datetime('now')),
            FOREIGN KEY(operador_id) REFERENCES operadores(id)
        )
    """)

    try:
        cur.execute("SELECT COUNT(*) FROM usuarios")
        count = cur.fetchone()[0]
        
        if count == 0:
            # Primeiro acesso: cria "admin" com a senha de ADMIN_PASSWORD
            # (ou uma aleatória, mostrada uma única vez no terminal).
            import secrets
            senha = os.environ.get("ADMIN_PASSWORD") or secrets.token_urlsafe(9)
            cur.execute("INSERT INTO usuarios(nome, senha_hash) VALUES (?, ?)", ("admin", generate_password_hash(senha)))
            if not os.environ.get("ADMIN_PASSWORD"):
                print(f"Usuário 'admin' criado. Senha inicial: {senha}  (troque em /usuarios)")
    except sqlite3.OperationalError as e:
        print(f"Erro ao criar usuários: {e}")
        # Table might not exist yet, will be created on next run
        pass

    conn.commit()
    conn.close()

def audit(action: str, details: dict):
    usuario = session.get("usuario_nome", "Sistema")
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("INSERT INTO audit_log(usuario,action,details) VALUES (?,?,?)",
                (usuario, action, json.dumps(details, ensure_ascii=False)))
    conn.commit()
    conn.close()

def get_operadores():
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql("SELECT * FROM operadores ORDER BY nome", conn)
    conn.close()
    return df.to_dict("records")

def get_operador(oid:int):
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql("SELECT * FROM operadores WHERE id=?", conn, params=(oid,))
    conn.close()
    return (df.to_dict("records")[0] if not df.empty else None)

def exists_nome(nome:str, ignore_id:int|None=None)->bool:
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    if ignore_id is None:
        cur.execute("SELECT 1 FROM operadores WHERE lower(nome)=lower(?) LIMIT 1", (nome.strip(),))
    else:
        cur.execute("SELECT 1 FROM operadores WHERE lower(nome)=lower(?) AND id<>? LIMIT 1", (nome.strip(),ignore_id))
    ok = cur.fetchone() is not None
    conn.close()
    return ok

def get_feriados_extra(ano:int, mes:int):
    conn = sqlite3.connect(DB_PATH)
    ini = f"{ano}-{mes:02d}-01"
    last = calendar.monthrange(ano, mes)[1]
    fim = f"{ano}-{mes:02d}-{last:02d}"
    df = pd.read_sql("SELECT * FROM feriados_extra WHERE date(data) BETWEEN ? AND ? ORDER BY data",
                     conn, params=(ini,fim))
    conn.close()
    extra = df.to_dict("records")
    s = {x["data"] for x in extra}
    return extra, s

def add_feriado_extra(data_iso, nome, escopo):
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    cur.execute("INSERT INTO feriados_extra(data,nome,escopo) VALUES(?,?,?)",(data_iso,nome.strip(),escopo))
    conn.commit(); conn.close()
    audit("feriado_add", {"data":data_iso,"nome":nome,"escopo":escopo})

def upd_feriado_extra(fid, data_iso, nome, escopo):
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    cur.execute("UPDATE feriados_extra SET data=?, nome=?, escopo=? WHERE id=?",
                (data_iso,nome.strip(),escopo,fid))
    conn.commit(); conn.close()
    audit("feriado_edit", {"id":fid,"data":data_iso,"nome":nome,"escopo":escopo})

def del_feriado_extra(fid):
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    cur.execute("DELETE FROM feriados_extra WHERE id=?", (fid,))
    conn.commit(); conn.close()
    audit("feriado_delete", {"id":fid})

def get_overrides_month(ano:int, mes:int):
    conn = sqlite3.connect(DB_PATH)
    ini = f"{ano}-{mes:02d}-01"; last = calendar.monthrange(ano, mes)[1]; fim = f"{ano}-{mes:02d}-{last:02d}"
    df = pd.read_sql("""
      SELECT so.*, o.nome AS operador_nome
      FROM schedule_overrides so
      JOIN operadores o ON o.id=so.operador_id
      WHERE date(so.data) BETWEEN ? AND ?
      ORDER BY so.data, operador_nome
    """, conn, params=(ini,fim))
    conn.close()
    return df.to_dict("records")

def add_override(operador_id:int, data_iso:str, status:str, domingo_turno:str|None, note:str|None):
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    cur.execute("""INSERT INTO schedule_overrides(operador_id,data,status,domingo_turno,note)
                   VALUES(?,?,?,?,?)""", (operador_id,data_iso,status,domingo_turno,note))
    conn.commit(); conn.close()
    audit("override_add", {"operador_id":operador_id,"data":data_iso,"status":status,"turno":domingo_turno,"note":note})

def del_override(override_id:int):
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    cur.execute("DELETE FROM schedule_overrides WHERE id=?", (override_id,))
    conn.commit(); conn.close()
    audit("override_delete", {"id":override_id})

def last_sunday(ano:int, mes:int)->date:
    last = calendar.monthrange(ano, mes)[1]
    d = date(ano, mes, last)
    while d.weekday()!=6: d = date(ano, mes, d.day-1)
    return d

def get_internacionais(ano:int, mes:int):
    base = {
        f"{ano}-01-01":"New Year's Day",
        f"{ano}-03-08":"International Women's Day",
        f"{ano}-05-01":"International Workers' Day",
        f"{ano}-10-31":"Halloween",
        f"{ano}-12-25":"Christmas Day",
    }
    out=[]
    for iso,nome in base.items():
        dt = datetime.strptime(iso,"%Y-%m-%d").date()
        if dt.year==ano and dt.month==mes: out.append({"data":iso,"nome":nome})
    return sorted(out,key=lambda x:x["data"])

def action_allowed_by_password()->bool:
    # Ações de escrita exigem login (usuários da tabela "usuarios")
    return bool(session.get("auth_ok"))

def get_folgas_administrativas(ano=None, mes=None):
    """Get administrative leaves grouped by operator, optionally filtered by month/year"""
    # define período
    if ano is None or mes is None:
        try:
            ano = int(session.get('periodo_ano') or date.today().year)
            mes = int(session.get('periodo_mes') or date.today().month)
        except Exception:
            ano = date.today().year
            mes = date.today().month
    # datas para filtro
    from datetime import date, timedelta
    import calendar
    start = date(ano, mes, 1)
    last_day = calendar.monthrange(ano, mes)[1]
    end = date(ano, mes, last_day)
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql(f"""
        SELECT fa.*, o.nome AS operador_nome
        FROM folgas_administrativas fa
        JOIN operadores o ON o.id = fa.operador_id
        WHERE date(fa.data) >= date('{start.isoformat()}')
          AND date(fa.data) <= date('{end.isoformat()}')
        ORDER BY o.nome, fa.data
    """, conn)
    conn.close()
    # Group by operator
    grouped = {}
    for _, row in df.iterrows():
        nome = row['operador_nome']
        if nome not in grouped:
            grouped[nome] = []
        grouped[nome].append({
            'id': row['id'],
            'operador_id': row['operador_id'],
            'data': row['data'],
            'tipo': row['tipo'],
            'lancado_dp': row['lancado_dp']
        })
    return grouped


def add_folga_administrativa(operador_id: int, data_iso: str, tipo: str):
    """Add a new administrative leave"""
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO folgas_administrativas(operador_id, data, tipo)
        VALUES(?, ?, ?)
    """, (operador_id, data_iso, tipo))
    conn.commit()
    conn.close()
    audit("folga_admin_add", {"operador_id": operador_id, "data": data_iso, "tipo": tipo})

def update_folga_administrativa(folga_id: int, tipo: str, lancado_dp: int):
    """Update an administrative leave"""
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        UPDATE folgas_administrativas
        SET tipo = ?, lancado_dp = ?
        WHERE id = ?
    """, (tipo, lancado_dp, folga_id))
    conn.commit()
    conn.close()
    audit("folga_admin_update", {"id": folga_id, "tipo": tipo, "lancado_dp": lancado_dp})

def delete_folga_administrativa(folga_id: int):
    """Delete an administrative leave"""
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM folgas_administrativas WHERE id = ?", (folga_id,))
    conn.commit()
    conn.close()
    audit("folga_admin_delete", {"id": folga_id})

def gerar_escala(ano:int, mes:int, operadores:list[dict], extra_iso:set[str])->dict:
    br_h = holidays.Brazil()
    last_day = calendar.monthrange(ano, mes)[1]
    datas = [date(ano, mes, d) for d in range(1,last_day+1)]
    domingos = [d for d in datas if d.weekday()==6]
    if not operadores:
        vazia = pd.DataFrame(columns=["Data","DiaSemana","Feriado","Operador","Departamento","FixoDomingo","Status","DomingoTurno","OperadorId"])
        return {"schedule_df":vazia,"domingos_agrupados":[],"folgas_por_operador":{}}

    ultimo_domingo = max(domingos)
    primeiros_4_domingos = sorted(domingos)[:4]
    quinto_domingo = sorted(domingos)[4] if len(domingos) == 5 else None
    
    def shift_order(turno_label: str) -> int:
        """Returns sort order for shifts: manhã=1, intermediário=2, intermediário2=3, noite=4"""
        if "Manhã" in turno_label:
            return 1
        elif "Intermediário 2" in turno_label:
            return 3
        elif "Intermediário" in turno_label:
            return 2
        elif "Noite" in turno_label:
            return 4
        return 5  # Unknown shifts go last
    
    estado = { op["id"]:{
        "nome":op["nome"],"dep":op["departamento"],
        "fixo":int(op["fixo_domingo"])==1, "turno":(op.get("domingo_turno") or None),
        "consec":0
    } for op in operadores }

    registros=[]
    for dt in datas:
        is_sab = (dt.weekday()==5); is_dom = (dt.weekday()==6); is_ult = (dt==ultimo_domingo)
        iso = dt.strftime("%Y-%m-%d")
        is_fer = (dt in br_h) or (iso in extra_iso)
        is_primeiro_4_dom = dt in primeiros_4_domingos
        is_quinto_dom = (quinto_domingo and dt == quinto_domingo)

        dia=[]
        for op in operadores:
            oid=op["id"]; st=estado[oid]
            forced_off=False; forced_work=False; turno=None

            if st["fixo"]:
                if is_sab: forced_off=True
                elif is_dom:
                    if is_ult or is_quinto_dom: 
                        forced_off=True
                    elif is_primeiro_4_dom:
                        forced_work=True; turno=st["turno"]
            else:
                if is_primeiro_4_dom and is_dom:
                    forced_off=True

            if st["consec"]>=6: forced_off=True; forced_work=False; turno=None

            if forced_off: status="FOLGA"; consec=0
            elif forced_work: status="TRABALHA"; consec=st["consec"]+1
            else:
                if (dt.day+oid)%2==0: status="TRABALHA"; consec=st["consec"]+1
                else: status="FOLGA"; consec=0

            dia.append({"oid":oid,"nome":st["nome"],"dep":st["dep"],"status":status,
                        "turno":turno if (is_dom and status=="TRABALHA") else None,
                        "consec":consec,"elegivel":(not st["fixo"]) and is_dom and (st["consec"]<6),
                        "fixo":st["fixo"]})

        if is_dom:
            if is_quinto_dom:
                # Allow non-fixed operators to work on 5th Sunday
                for r in dia:
                    if r["fixo"]:
                        r["status"] = "FOLGA"
                        r["consec"] = 0
                        r["turno"] = None
            elif is_ult and not is_quinto_dom:
                # Original logic for last Sunday when there's no 5th Sunday
                for r in dia:
                    if not r["fixo"]:
                        r["status"] = "FOLGA"
                        r["consec"] = 0
                        r["turno"] = None
            
            for dep, minimo in MIN_DOMINGO.items():
                trab = [r for r in dia if r["dep"]==dep and r["status"]=="TRABALHA"]
                faltam = max(0, minimo-len(trab))
                if faltam>0:
                    cand = [r for r in dia if r["dep"]==dep and r["status"]=="FOLGA" and r["elegivel"]]
                    cand.sort(key=lambda r:r["oid"])
                    for r in cand[:faltam]:
                        r["status"]="TRABALHA"; r["consec"]=r["consec"]+1

            for dep2, cotas in MIN_TURNOS.items():
                if not cotas: continue
                trab = [r for r in dia if r["dep"]==dep2 and r["status"]=="TRABALHA"]

                def count_turno(lst):
                    c={"manha":0,"intermediario":0,"intermediario2":0,"noite":0}
                    for rr in lst:
                        if rr["turno"] in c: c[rr["turno"]]+=1
                    return c
                cont=count_turno(trab)

                def need():
                    d={t:max(0,cotas.get(t,0)-cont.get(t,0)) for t in cotas}
                    order={"manha":4,"intermediario":3,"intermediario2":2,"noite":1}
                    t=max(d,key=lambda k:(d[k],order[k])); return t,d[t]

                for rr in trab:
                    if rr["turno"] is None:
                        t,f=need()
                        if f>0: rr["turno"]=t; cont[t]+=1

                cont=count_turno(trab)
                while True:
                    t,f=need()
                    if f<=0: break
                    cand=[r for r in dia if r["dep"]==dep2 and r["status"]=="FOLGA" and r["elegivel"]]
                    if not cand: break
                    cand.sort(key=lambda r:r["oid"])
                    e=cand[0]; e["status"]="TRABALHA"; e["consec"]=e["consec"]+1; e["turno"]=t; trab.append(e); cont[t]+=1

        for r in dia:
            estado[r["oid"]]["consec"]=r["consec"]
            registros.append({
                "Data": iso,
                "DiaSemana": calendar.day_name[dt.weekday()],
                "Feriado": "Sim" if is_fer else "Não",
                "Operador": r["nome"], "Departamento": r["dep"], "FixoDomingo": "Sim" if r["fixo"] else "Não",
                "Status": r["status"],
                "DomingoTurno": TURNOS_LABEL.get(r["turno"], "") if (is_dom and r["status"]=="TRABALHA") else "",
                "OperadorId": r["oid"]
            })

    schedule_df = pd.DataFrame(registros)

    for o in get_overrides_month(ano, mes):
        m = (schedule_df["OperadorId"]==o["operador_id"]) & (schedule_df["Data"]==o["data"])
        if m.any():
            schedule_df.loc[m, "Status"] = o["status"]
            dt = datetime.strptime(o["data"], "%Y-%m-%d").date()
            if dt.weekday()==6 and o["status"]=="TRABALHA":
                lbl = TURNOS_LABEL.get(o["domingo_turno"] or "", "")
                if lbl: schedule_df.loc[m, "DomingoTurno"] = lbl

    domingos_agrupados = []
    for d in [x for x in datas if x.weekday()==6]:
        di = d.strftime("%Y-%m-%d")
        departamentos = []
        
        for dep in ["administrativo", "suporte"]:
            subset = schedule_df[(schedule_df["Data"]==di)&(schedule_df["Departamento"]==dep)&(schedule_df["Status"]=="TRABALHA")&(schedule_df["DomingoTurno"]!="")][["Operador","DomingoTurno"]]
            pares = [(row.Operador, row.DomingoTurno) for _, row in subset.iterrows()]
            pares.sort(key=lambda x: shift_order(x[1]))
            departamentos.append({
                "nome": dep.capitalize(),
                "operadores": pares
            })
        
        domingos_agrupados.append({
            "data": d,
            "departamentos": departamentos
        })

    folgas={}
    fixo_map={op["id"]:(int(op["fixo_domingo"])==1) for op in operadores}
    for oid, df_op in schedule_df.sort_values("Data").groupby("OperadorId"):
        nome = df_op["Operador"].iloc[0]; is_fixo=fixo_map.get(oid,False)
        comp=[]
        if is_fixo:
            for _,row in df_op.iterrows():
                if row["Status"]=="FOLGA":
                    d = datetime.strptime(row["Data"], "%Y-%m-%d").date()
                    if d.weekday() in (5,6): comp.append(d)
            df_op=df_op.reset_index(drop=True)
            for i in range(len(df_op)):
                r=df_op.loc[i]
                d=datetime.strptime(r["Data"],"%Y-%m-%d").date()
                if r["Status"]=="TRABALHA" and r["Feriado"]=="Sim" and d.weekday()==6:
                    j=i+1
                    while j<len(df_op):
                        r2=df_op.loc[j]
                        if r2["Status"]=="FOLGA":
                            comp.append(datetime.strptime(r2["Data"],"%Y-%m-%d").date()); break
                        j+=1
        else:
            df_op=df_op.reset_index(drop=True)
            for i in range(len(df_op)):
                r=df_op.loc[i]
                d=datetime.strptime(r["Data"],"%Y-%m-%d").date()
                if r["Status"]=="TRABALHA" and (d.weekday()==6 or r["Feriado"]=="Sim"):
                    j=i+1
                    while j<len(df_op):
                        r2=df_op.loc[j]
                        if r2["Status"]=="FOLGA":
                            comp.append(datetime.strptime(r2["Data"],"%Y-%m-%d").date()); break
                        j+=1
        folgas[nome]=[d.strftime("%d/%m/%Y") for d in sorted(set(comp))]

    return {"schedule_df":schedule_df,"domingos_agrupados":domingos_agrupados,"folgas_por_operador":folgas}

def get_usuarios():
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql("SELECT id, nome, created_at FROM usuarios ORDER BY nome", conn)
    conn.close()
    return df.to_dict("records")

def get_usuario(uid: int):
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql("SELECT id, nome, created_at FROM usuarios WHERE id=?", conn, params=(uid,))
    conn.close()
    return (df.to_dict("records")[0] if not df.empty else None)

def usuario_exists(nome: str, ignore_id: int|None=None) -> bool:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    if ignore_id is None:
        cur.execute("SELECT 1 FROM usuarios WHERE lower(nome)=lower(?) LIMIT 1", (nome.strip(),))
    else:
        cur.execute("SELECT 1 FROM usuarios WHERE lower(nome)=lower(?) AND id<>? LIMIT 1", (nome.strip(), ignore_id))
    ok = cur.fetchone() is not None
    conn.close()
    return ok


def _try_insert_folga_admin(operador_id:int, iso_date:str, tipo:str='banco'):
    """Insere em folgas_administrativas respeitando a regra 1 por setor/dia.
    Retorna True se criou, False se pulou por conflito.
    """
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT departamento FROM operadores WHERE id=?", (operador_id,))
    r = cur.fetchone()
    conn.close()
    dep = r[0] if r else None
    if dep and 'has_admin_leave_in_department_on' in globals():
        conflito = has_admin_leave_in_department_on(iso_date, dep, exclude_operador_id=operador_id)
        if conflito:
            try:
                audit("folga_admin_skip_por_departamento", {"operador_id": operador_id, "data": iso_date, "dep": dep, "conflito_com": conflito})
            except Exception:
                pass
            return False
    conn2 = sqlite3.connect(DB_PATH)
    cur2 = conn2.cursor()
    cur2.execute("SELECT 1 FROM folgas_administrativas WHERE operador_id=? AND date(data)=date(?)", (operador_id, iso_date))
    if cur2.fetchone():
        conn2.close()
        return False
    cur2.execute("INSERT INTO folgas_administrativas(operador_id, data, tipo) VALUES(?,?,?)", (operador_id, iso_date, tipo))
    conn2.commit(); conn2.close()
    try:
        audit("folga_admin_insert", {"operador_id": operador_id, "data": iso_date, "tipo": tipo})
    except Exception:
        pass
    return True

@app.post("/auth")
def do_auth():
    try:
        nome = request.form.get("username", "").strip()
        senha = request.form.get("password", "")
        nxt = request.form.get("next") or url_for("index")
        
        if not nome or not senha:
            flash("Usuário e senha são obrigatórios.")
            audit("auth_fail", {"username": nome, "reason": "empty_fields"})
            return redirect(url_for("index"))
        
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT id, nome, senha_hash FROM usuarios WHERE lower(nome)=lower(?)", (nome,))
        user = cur.fetchone()
        conn.close()
        
        if user and check_password_hash(user[2], senha):
            session["auth_ok"] = True
            session["usuario_id"] = user[0]
            session["usuario_nome"] = user[1]
            audit("auth_ok", {"next": nxt})
            return redirect(nxt)
        
        flash("Usuário ou senha incorretos.")
        audit("auth_fail", {"username": nome, "reason": "invalid_credentials"})
        return redirect(url_for("index"))
    except Exception as e:
        print(f"Auth error: {e}")
        flash("Erro ao fazer login. Tente novamente.")
        audit("auth_error", {"error": str(e)})
        return redirect(url_for("index"))

@app.get("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.post("/alterar_escala_manual")
def alterar_escala_manual():
    if not session.get("auth_ok"):
        flash("Faça login para continuar.")
        return redirect(url_for("index"))

    modo = request.form.get("modo")
    try:
        data_a = request.form.get("data_a")
        data_b = request.form.get("data_b")
        operador_id = int(request.form.get("operador_id")) if request.form.get("operador_id") else None
        status = request.form.get("status")
        turno = request.form.get("turno") or None
        sub_id = int(request.form.get("substituto_id")) if request.form.get("substituto_id") else None
        registrar_admin = bool(request.form.get("registrar_admin"))
    except Exception:
        flash("Dados inválidos.")
        return redirect(url_for("index"))

    def _assign_trabalha(oid, iso, turn, motivo):
        o = get_operador(oid)
        if o and int(o.get("fora_escala", 0)) == 1:
            flash(f"Operador {o['nome']} está 'Fora da escala' e não pode receber TRABALHO.")
            return False
        add_override(oid, iso, "TRABALHA", turn, motivo)
        return True

    def _assign_folga(oid, iso, motivo, criar_admin):
        add_override(oid, iso, "FOLGA", None, motivo)
        if criar_admin:
            _try_insert_folga_admin(oid, iso, "banco")
        return True

    if modo == "faltou_compensar":
        if not (operador_id and data_a and data_b):
            flash("Informe operador, data do falta e data de compensação.")
            return redirect(url_for("index"))
        _assign_folga(operador_id, data_a, "Manual: faltou, virou folga", True)
        if not turno:
            op = get_operador(operador_id)
            turno = op.get("domingo_turno") if op else None
        ok = _assign_trabalha(operador_id, data_b, turno, "Manual: compensação de falta")
        if ok:
            flash("Ajuste aplicado: folga no dia da falta e trabalho na data de compensação.")
            try: audit("manual_faltou_compensar", {"operador_id": operador_id, "data_falta": data_a, "data_comp": data_b, "turno": turno}); 
            except Exception: pass

    elif modo == "definir_status":
        if not (operador_id and data_a and status):
            flash("Informe operador, data e status.")
            return redirect(url_for("index"))
        if status == "TRABALHA":
            if not turno:
                op = get_operador(operador_id)
                turno = op.get("domingo_turno") if op else None
            ok = _assign_trabalha(operador_id, data_a, turno, "Manual: definir TRABALHA")
            if ok: flash("Ajuste aplicado: TRABALHA no dia definido.")
        else:
            _assign_folga(operador_id, data_a, "Manual: definir FOLGA", registrar_admin)
            flash("Ajuste aplicado: FOLGA no dia definido.")
        try: audit("manual_definir_status", {"operador_id": operador_id, "data": data_a, "status": status, "turno": turno, "registrar_admin": registrar_admin}); 
        except Exception: pass

    elif modo == "substituir":
        if not (operador_id and sub_id and data_a):
            flash("Informe quem sai, quem entra e a data.")
            return redirect(url_for("index"))
        if operador_id == sub_id:
            flash("Operador de saída e substituto não podem ser o mesmo.")
            return redirect(url_for("index"))
        _assign_folga(operador_id, data_a, "Manual: substituído (FOLGA)", registrar_admin)
        if not turno:
            op2 = get_operador(sub_id)
            turno = op2.get("domingo_turno") if op2 else None
        ok = _assign_trabalha(sub_id, data_a, turno, f"Manual: substitui operador {operador_id}")
        if ok:
            flash("Substituição aplicada com sucesso.")
            try: audit("manual_substituir", {"sai": operador_id, "entra": sub_id, "data": data_a, "turno": turno, "registrar_admin": registrar_admin}); 
            except Exception: pass
    else:
        flash("Modo inválido.")
    return redirect(url_for("index"))

@app.route("/", methods=["GET","POST"])
def index():
    hoje = date.today()
    ano = int((request.form.get('ano') or request.args.get('ano') or hoje.year))
    mes = int((request.form.get('mes') or request.args.get('mes') or hoje.month))
    # período atual fica na sessão para as outras abas
    session['periodo_ano'] = ano
    session['periodo_mes'] = mes

    ops = get_operadores()
    extra_list, extra_set = get_feriados_extra(ano, mes)
    escala = gerar_escala(ano, mes, ops, extra_set)
    overrides = get_overrides_month(ano, mes)

    domingos_agrupados = escala["domingos_agrupados"]

    folgas_rows=[{"nome":n,"dias":" - ".join(lst)} for n,lst in sorted(escala["folgas_por_operador"].items()) if lst]

    br = holidays.Brazil()
    last = calendar.monthrange(ano, mes)[1]
    nacionais=[]
    for dia in range(1,last+1):
        dt = date(ano, mes, dia)
        if dt in br:
            nacionais.append({"data":dt.strftime("%Y-%m-%d"),"nome":br.get(dt)})
    internacionais = get_internacionais(ano, mes)

    return render_template("index.html",
        ano=ano, mes=mes,
        domingos_agrupados=domingos_agrupados,
        folgas_rows=folgas_rows,
        operadores=ops, TURNOS_LABEL=TURNOS_LABEL,
        nacionais=nacionais, internacionais=internacionais,
        feriados_extra=extra_list, overrides=overrides,
        auth_ok=session.get("auth_ok", False)
    )

@app.post("/adicionar_feriado")
def adicionar_feriado():
    data_iso = request.form["data"]
    nome = request.form["nome"]
    escopo = request.form["escopo"]
    
    add_feriado_extra(data_iso, nome, escopo)
    
    operadores_selecionados = request.form.getlist("operadores[]")
    
    if operadores_selecionados:
        dt = datetime.strptime(data_iso, "%Y-%m-%d").date()
        
        for op_data in operadores_selecionados:
            # Format: "operador_id:turno"
            parts = op_data.split(":")
            if len(parts) != 2:
                continue
                
            operador_id = int(parts[0])
            turno = parts[1]
            
            add_override(operador_id, data_iso, "TRABALHA", turno, f"Trabalha no feriado: {nome}")
            
            # Find the next day where operator is scheduled to work
            folga_date = dt + pd.Timedelta(days=1)
            max_search_days = 30  # Search up to 30 days ahead
            
            ops = get_operadores()
            found_folga = False
            
            for days_ahead in range(1, max_search_days + 1):
                check_date = dt + pd.Timedelta(days=days_ahead)
                
                # Skip weekends for compensatory day off
                if check_date.weekday() in (5, 6):  # Saturday or Sunday
                    continue
                
                # Generate schedule for that month to check if operator works that day
                _, extra_set = get_feriados_extra(check_date.year, check_date.month)
                escala = gerar_escala(check_date.year, check_date.month, ops, extra_set)
                schedule_df = escala["schedule_df"]
                
                # Check if operator is scheduled to work on this day
                op_schedule = schedule_df[
                    (schedule_df["OperadorId"] == operador_id) & 
                    (schedule_df["Data"] == check_date.strftime("%Y-%m-%d")) &
                    (schedule_df["Status"] == "TRABALHA")
                ]
                
                if not op_schedule.empty:
                    # Found a working day - assign as compensatory day off
                    folga_iso = check_date.strftime("%Y-%m-%d")
                    add_override(operador_id, folga_iso, "FOLGA", None, 
                               f"Folga compensatória do feriado {nome} ({data_iso})")
                    found_folga = True
                    break
            
            if not found_folga:
                # If no working day found in next 30 days, just add 1 day after holiday
                folga_iso = (dt + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
                add_override(operador_id, folga_iso, "FOLGA", None, 
                           f"Folga compensatória do feriado {nome} ({data_iso})")
    
    return redirect(url_for("index", ano=dt.year, mes=dt.month))

@app.post("/atualizar_feriado/<int:fid>")
def atualizar_feriado(fid):
    upd_feriado_extra(fid, request.form["data"], request.form["nome"], request.form["escopo"])
    dt = datetime.strptime(request.form["data"], "%Y-%m-%d").date()
    return redirect(url_for("index", ano=dt.year, mes=dt.month))

@app.post("/excluir_feriado/<int:fid>")
def excluir_feriado(fid):
    del_feriado_extra(fid)
    return redirect(url_for("index"))

@app.post("/override")
def create_override():
    if not session.get("auth_ok"):
        flash("Faça login para editar a escala.")
        return redirect(url_for("index"))
    operador_id = int(request.form["operador_id"])
    data_iso = request.form["data"]
    status = request.form["status"]
    domingo_turno = request.form.get("domingo_turno") or None
    note = request.form.get("note") or None
    add_override(operador_id, data_iso, status, domingo_turno, note)
    dt = datetime.strptime(data_iso, "%Y-%m-%d").date()
    return redirect(url_for("index", ano=dt.year, mes=dt.month))

@app.post("/override/delete/<int:override_id>")
def remove_override(override_id):
    if not session.get("auth_ok"):
        flash("Faça login para excluir overrides.")
        return redirect(url_for("index"))
    del_override(override_id)
    return redirect(url_for("index"))

@app.post("/swap_domingo")
def swap_domingo():
    if not session.get("auth_ok"):
        flash("Senha obrigatória para trocar domingo.")
        return redirect(url_for("index"))
    operador_id = int(request.form["operador_id"])
    data_iso = request.form["data"]
    op = get_operador(operador_id)
    if not op:
        flash("Operador não encontrado.")
        return redirect(url_for("index"))
    turno = op.get("domingo_turno")
    d = datetime.strptime(data_iso, "%Y-%m-%d").date()
    ultimo = last_sunday(d.year, d.month).strftime("%Y-%m-%d")
    add_override(operador_id, data_iso, "FOLGA", None, "swap: folga no domingo escolhido")
    add_override(operador_id, ultimo, "TRABALHA", turno, "swap: trabalha no último domingo")
    return redirect(url_for("index", ano=d.year, mes=d.month))

@app.post("/exportar_csv")
def exportar_csv():
    ano = int(request.form["ano"]); mes = int(request.form["mes"])
    ops = get_operadores(); _, extra_set = get_feriados_extra(ano, mes)
    df = gerar_escala(ano, mes, ops, extra_set)["schedule_df"]
    if df.empty: return "Sem dados para exportar.", 400
    buf = BytesIO(df.to_csv(index=False).encode("utf-8")); buf.seek(0)
    return send_file(buf, mimetype="text/csv", as_attachment=True, download_name=f"escala_{ano}_{mes:02d}.csv")

@app.get("/operadores")
def operadores():
    if not session.get("auth_ok"):
        return render_template("password_gate.html", next=url_for("operadores"))
    lista = get_operadores()
    return render_template("operadores.html", operadores=lista, TURNOS_LABEL=TURNOS_LABEL)

@app.post("/adicionar_operador")
def adicionar_operador():
    if not session.get("auth_ok"):
        flash("Faça login para gerenciar operadores.")
        return redirect(url_for("index"))
    nome = request.form["nome"].strip()
    departamento = (request.form["departamento"].strip().lower())
    if departamento not in ("administrativo","suporte"): departamento="suporte"
    fixo_domingo = 1 if request.form.get("fixo_domingo") else 0
    domingo_turno = request.form.get("domingo_turno") if fixo_domingo else None
    if domingo_turno not in ("manha","intermediario","intermediario2","noite"): domingo_turno = None
    if exists_nome(nome):
        flash("Já existe um operador com esse nome."); return redirect(url_for("operadores"))
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    try:
        cur.execute("INSERT INTO operadores(nome,departamento,fixo_domingo,domingo_turno) VALUES(?,?,?,?)",
                    (nome,departamento,fixo_domingo,domingo_turno))
        conn.commit(); audit("operador_add", {"nome":nome,"dep":departamento,"fixo":fixo_domingo,"turno":domingo_turno})
    except sqlite3.IntegrityError:
        flash("Não foi possível salvar: nome duplicado.")
    finally:
        conn.close()
    return redirect(url_for("operadores"))

@app.post("/excluir_operador/<int:operador_id>")
def excluir_operador(operador_id):
    if not session.get("auth_ok"):
        flash("Faça login para gerenciar operadores.")
        return redirect(url_for("index"))
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    cur.execute("DELETE FROM operadores WHERE id=?", (operador_id,))
    conn.commit(); conn.close()
    audit("operador_delete", {"id":operador_id})
    return redirect(url_for("operadores"))

@app.route("/editar_operador/<int:operador_id>", methods=["GET","POST"])
def editar_operador(operador_id):
    if not session.get("auth_ok"):
        return render_template("password_gate.html", next=url_for("editar_operador", operador_id=operador_id))
    if request.method=="GET":
        op = get_operador(operador_id)
        if not op: return "Operador não encontrado", 404
        return render_template("editar_operador.html", op=op, TURNOS_LABEL=TURNOS_LABEL)
    nome = request.form["nome"].strip()
    departamento = (request.form["departamento"].strip().lower())
    if departamento not in ("administrativo","suporte"): departamento="suporte"
    fixo_domingo = 1 if request.form.get("fixo_domingo") else 0
    domingo_turno = request.form.get("domingo_turno") if fixo_domingo else None
    if domingo_turno not in ("manha","intermediario","intermediario2","noite"): domingo_turno = None
    if exists_nome(nome, ignore_id=operador_id):
        flash("Já existe um operador com esse nome."); return redirect(url_for("operadores"))
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    cur.execute("""UPDATE operadores SET nome=?, departamento=?, fixo_domingo=?, domingo_turno=? WHERE id=?""",
                (nome,departamento,fixo_domingo,domingo_turno,operador_id))
    conn.commit(); conn.close()
    audit("operador_edit", {"id":operador_id,"nome":nome,"dep":departamento,"fixo":fixo_domingo,"turno":domingo_turno})
    return redirect(url_for("operadores"))

@app.get("/logs")
def logs():
    if not session.get("auth_ok"):
        return render_template("password_gate.html", next=url_for("logs"))
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql("SELECT * FROM audit_log ORDER BY id DESC LIMIT 500", conn)
        conn.close()
        rows = df.to_dict("records") if not df.empty else []
        return render_template("logs.html", rows=rows)
    except Exception as e:
        return f"<h3>Erro ao carregar logs</h3><pre>{e}</pre>", 200

@app.get("/usuarios")
def usuarios_page():
    if not session.get("auth_ok"):
        return render_template("password_gate.html", next=url_for("usuarios_page"))
    lista = get_usuarios()
    return render_template("usuarios.html", usuarios=lista)

@app.post("/adicionar_usuario")
def adicionar_usuario():
    if not session.get("auth_ok"):
        flash("Faça login para gerenciar usuários.")
        return redirect(url_for("index"))
    
    nome = request.form["nome"].strip()
    senha = request.form["senha"].strip()
    
    if not nome or not senha:
        flash("Nome e senha são obrigatórios.")
        return redirect(url_for("usuarios_page"))
    
    if len(senha) < 4:
        flash("A senha deve ter pelo menos 4 caracteres.")
        return redirect(url_for("usuarios_page"))
    
    if usuario_exists(nome):
        flash("Já existe um usuário com esse nome.")
        return redirect(url_for("usuarios_page"))
    
    senha_hash = generate_password_hash(senha)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    try:
        cur.execute("INSERT INTO usuarios(nome, senha_hash) VALUES(?, ?)", (nome, senha_hash))
        conn.commit()
        audit("usuario_add", {"nome": nome})
        flash(f"Usuário '{nome}' adicionado com sucesso!")
    except sqlite3.IntegrityError:
        flash("Não foi possível salvar: nome duplicado.")
    finally:
        conn.close()
    
    return redirect(url_for("usuarios_page"))

@app.post("/excluir_usuario/<int:usuario_id>")
def excluir_usuario(usuario_id):
    if not session.get("auth_ok"):
        flash("Faça login para gerenciar usuários.")
        return redirect(url_for("index"))
    
    if session.get("usuario_id") == usuario_id:
        flash("Você não pode excluir seu próprio usuário.")
        return redirect(url_for("usuarios_page"))
    
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM usuarios")
    if cur.fetchone()[0] <= 1:
        flash("Não é possível excluir o último usuário do sistema.")
        conn.close()
        return redirect(url_for("usuarios_page"))
    
    cur.execute("DELETE FROM usuarios WHERE id=?", (usuario_id,))
    conn.commit()
    conn.close()
    
    audit("usuario_delete", {"id": usuario_id})
    flash("Usuário excluído com sucesso!")
    return redirect(url_for("usuarios_page"))

@app.post("/alterar_senha/<int:usuario_id>")
def alterar_senha(usuario_id):
    if not session.get("auth_ok"):
        flash("Faça login para alterar senhas.")
        return redirect(url_for("index"))
    
    nova_senha = request.form["nova_senha"].strip()
    
    if not nova_senha:
        flash("A nova senha não pode estar vazia.")
        return redirect(url_for("usuarios_page"))
    
    if len(nova_senha) < 4:
        flash("A senha deve ter pelo menos 4 caracteres.")
        return redirect(url_for("usuarios_page"))
    
    senha_hash = generate_password_hash(nova_senha)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE usuarios SET senha_hash=? WHERE id=?", (senha_hash, usuario_id))
    conn.commit()
    conn.close()
    
    audit("usuario_senha_alterada", {"id": usuario_id})
    flash("Senha alterada com sucesso!")
    return redirect(url_for("usuarios_page"))


@app.get("/ajustes")
def ajustes_page():
    if not session.get("auth_ok"):
        return render_template("password_gate.html", next=url_for("ajustes_page"))
    ops = get_operadores()
    hoje = date.today()
    ano = int(session.get("periodo_ano") or hoje.year)
    mes = int(session.get("periodo_mes") or hoje.month)
    return render_template("ajustes.html", operadores=ops, ano=ano, mes=mes)

@app.get("/folgas_administrativas")
def folgas_administrativas_page():
    if not session.get("auth_ok"):
        return render_template("password_gate.html", next=url_for("folgas_administrativas_page"))
    # período selecionado (da sessão ou da data atual)
    hoje = date.today()
    ano = int(session.get("periodo_ano") or hoje.year)
    mes = int(session.get("periodo_mes") or hoje.month)
    folgas_grouped = get_folgas_administrativas(ano, mes)
    operadores = get_operadores()
    return render_template("folgas_administrativas.html", 
                         folgas_grouped=folgas_grouped,
                         operadores=operadores,
                         ano=ano, mes=mes)


@app.post("/adicionar_folga_administrativa")
def adicionar_folga_administrativa_route():
    if not session.get("auth_ok"):
        flash("Faça login para gerenciar folgas administrativas.")
        return redirect(url_for("index"))
    
    operador_id = int(request.form["operador_id"])
    data_iso = request.form["data"]
    tipo = request.form["tipo"]
    
    add_folga_administrativa(operador_id, data_iso, tipo)
    flash("Folga administrativa adicionada com sucesso!")
    return redirect(url_for("folgas_administrativas_page"))

@app.post("/atualizar_folga_administrativa/<int:folga_id>")
def atualizar_folga_administrativa_route(folga_id):
    if not session.get("auth_ok"):
        flash("Faça login para gerenciar folgas administrativas.")
        return redirect(url_for("index"))
    
    tipo = request.form["tipo"]
    lancado_dp = 1 if request.form.get("lancado_dp") else 0
    
    update_folga_administrativa(folga_id, tipo, lancado_dp)
    return redirect(url_for("folgas_administrativas_page"))

@app.post("/excluir_folga_administrativa/<int:folga_id>")
def excluir_folga_administrativa_route(folga_id):
    if not session.get("auth_ok"):
        flash("Faça login para gerenciar folgas administrativas.")
        return redirect(url_for("index"))
    
    delete_folga_administrativa(folga_id)
    flash("Folga administrativa excluída com sucesso!")
    return redirect(url_for("folgas_administrativas_page"))

if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False, threaded=True)


def merge_admin_folgas_into_card(ano:int, mes:int, folgas_por_operador:dict):
    try:
        admin = get_folgas_administrativas(ano, mes)
    except Exception:
        admin = []
    nome_by_id = {op["id"]: op["nome"] for op in get_operadores()}
    for fa in admin:
        oid = fa.get("operador_id") if isinstance(fa, dict) else None
        data_iso = fa.get("data") if isinstance(fa, dict) else None
        if not (oid and data_iso):
            continue
        try:
            from datetime import datetime as _dt
            dt = _dt.strptime(data_iso, "%Y-%m-%d").date()
        except Exception:
            continue
        if dt.year != ano or dt.month != mes: 
            continue
        nome = nome_by_id.get(oid)
        if not nome: 
            continue
        dbr = dt.strftime("%d/%m/%Y")
        lst = folgas_por_operador.get(nome, [])
        if dbr not in lst:
            lst.append(dbr)
            folgas_por_operador[nome] = lst
    return folgas_por_operador


if __name__ == "__main__":
    init_db()
    app.run(debug=os.environ.get("DEBUG") == "1", host=os.environ.get("HOST", "127.0.0.1"),
            port=int(os.environ.get("PORT", "5000")))
