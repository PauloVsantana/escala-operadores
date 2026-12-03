# Escala de operadores

![Capa do projeto](docs/capa.png)

Gerador de escala mensal para equipes de suporte e administrativo que trabalham aos domingos e feriados, feito em **Flask + SQLite**.

## O que ele resolve

- Gera a escala de **domingos** do mês respeitando o mínimo de pessoas por turno (manhã, intermediário, noite) em cada departamento
- Calcula as **folgas compensatórias** de quem trabalhou no domingo ou feriado
- Considera feriados **nacionais** (biblioteca `holidays`), internacionais e **locais** cadastrados na tela
- Permite **trocas manuais** (override) de um dia, troca de domingo entre operadores e operadores com turno fixo
- Registra **folgas administrativas** (banco de horas, atestado etc.) e marca quando já foram lançadas no DP
- **Log de auditoria** de cada alteração e exportação da escala em CSV
- Login com usuários próprios (senha com hash `werkzeug`); qualquer alteração exige estar logado

## Como rodar

```bash
pip install -r requirements.txt
python seed_demo.py      # opcional: 18 operadores fictícios
python app.py            # http://127.0.0.1:5000
```

No primeiro acesso é criado o usuário `admin`. A senha vem de `ADMIN_PASSWORD` ou, se ela estiver vazia, é gerada e mostrada uma vez no terminal. Troque em **Usuários**.

| Variável | Uso |
|---|---|
| `APP_SECRET_KEY` | Chave das sessões. Defina em produção |
| `ADMIN_PASSWORD` | Senha inicial do `admin` |
| `DB_PATH` | Caminho do SQLite (padrão `operadores.db`) |
| `PORT`, `HOST`, `DEBUG` | Servidor |

As regras de mínimo por turno ficam no topo de `app.py` (`MIN_DOMINGO`, `MIN_TURNOS`, `TURNOS_LABEL`).

## Autor

Paulo Vinicius Santana · Gerente de Suporte, NOC e N2
[LinkedIn](https://www.linkedin.com/in/paulo-vinicius-santana)
