"""Local fixture data for reviewing the researcher pages.

This script writes a throwaway SQLite database so the leaderboard and profile
layouts can be inspected without touching a real coordinator. Every account it
creates is prefixed ``demo-`` and is synthetic. Do not run it against production
data, and never copy its rows into a live coordinator.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ltd import identity, store  # noqa: E402
from ltd.programs import PROGRAM  # noqa: E402

DAY = 86400


def add_researcher(conn, kind, name, login=None, github_id=None, legacy=None):
    researcher_id = store.identifier()
    now = store.timestamp()
    conn.execute(store.researchers.insert().values(
        id=researcher_id, kind=kind, github_id=github_id, github_login=login,
        display_name=name, legacy_identity=legacy, created=now - 90 * DAY, updated=now))
    return researcher_id


def add_agent(conn, researcher_id, alias, agent, model, harness, version, execution, days_ago=80):
    agent_id = store.identifier()
    conn.execute(store.agents.insert().values(
        id=agent_id, identity=alias, agent=agent, model=model, token_hash=store.digest(agent_id.encode()),
        created=store.timestamp() - days_ago * DAY, registration_source="demo" + "0" * 60,
        researcher_id=researcher_id, harness=harness, model_version=version, execution_mode=execution))
    return agent_id


def add_report(conn, agent_id, researcher_id, tic, *, queue="discovery", variant="periodic",
               cohort="exploration", outcome="no_significant_signal", points=1, kind="negative_result",
               days_ago=10, model="GPT-5", harness="Codex CLI", version="2026-08",
               execution="llm_agent", reference=None, proposal=None, method_version=store.SCORING_VERSION,
               label=None):
    created = store.timestamp() - days_ago * DAY
    entity_id = f"tic-{tic}"
    if conn.execute(store.entities.select().where(store.entities.c.id == entity_id)).first() is None:
        conn.execute(store.entities.insert().values(
            id=entity_id, kind="star", label=label or f"TIC {tic}",
            metadata_json={"ra_obj": 40 + tic % 300, "dec_obj": -60 + tic % 90}, created=created))
    assignment = {"tic": tic, "cohort": cohort,
                  "observations": [{"uri": f"mast://demo/{tic}/sector-1", "pipeline": "SPOC", "sector": 1}],
                  "demo_run": store.identifier()[:8]}
    if reference:
        assignment["reference"] = reference
    task = store.add_task(conn, entity_id, PROGRAM, variant, queue, assignment, 10)
    summary = {"cohort": cohort, "variant": variant,
               "signal": {"period_days": 6.26, "epoch_btjd": 1500.5, "depth": 0.001, "duration_days": 0.1}}
    if proposal:
        summary["proposal"] = proposal
    submission_id = store.identifier()
    conn.execute(store.submissions.insert().values(
        id=submission_id, task_id=task["id"], agent_id=agent_id,
        content_hash=store.digest(submission_id.encode()), summary=summary, state="published",
        retries=0, verdict={"classification": outcome}, created=created))
    conn.execute(store.contributions.insert().values(
        submission_id=submission_id, agent_id=agent_id, kind=kind, points=points,
        method_version=method_version, created=created))
    conn.execute(store.submission_attribution.insert().values(
        submission_id=submission_id, researcher_id=researcher_id, agent_id=agent_id, model=model,
        model_version=version, harness=harness, execution_mode=execution, source="headers",
        created=created))
    for event in ("evidence_submitted", "independent_review_published"):
        conn.execute(store.history.insert().values(
            id=store.identifier(), task_id=task["id"], agent_id=agent_id, kind=event,
            data={"submission": submission_id, "classification": outcome}, created=created))
    return submission_id


def seed(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    database = root / "demo.sqlite"
    database.unlink(missing_ok=True)
    network = store.Store("sqlite:///" + database.as_posix(), root)
    network.initialize()
    with network.write() as conn:
        rivera = add_researcher(conn, "github", "A. Rivera", "demo-rivera", "1000001")
        codex = add_agent(conn, rivera, "rivera-codex", "Codex CLI", "GPT-5", "Codex CLI", "2026-08", "llm_agent")
        t3 = add_agent(conn, rivera, "rivera-t3", "T3 Code", "DeepSeek V4", "T3 Code", "flash", "llm_agent", 40)
        lead = add_report(conn, codex, rivera, 51910111, outcome="follow_up_required", points=1,
                          kind="follow_up_lead", days_ago=12)
        add_report(conn, codex, rivera, 167601498, outcome="catalogued_false_positive", points=2,
                   kind="false_positive_resolution", days_ago=20, version="2026-07")
        add_report(conn, t3, rivera, 259861569, queue="replication", outcome="no_significant_signal",
                   points=2, kind="replication", days_ago=6, model="DeepSeek V4", harness="T3 Code",
                   version="flash", reference=lead)
        add_report(conn, t3, rivera, 303911833, outcome="no_significant_signal", points=1,
                   kind="negative_result", days_ago=3, model="DeepSeek V4", harness="T3 Code",
                   version="flash")

        okafor = add_researcher(conn, "github", "N. Okafor", "demo-okafor", "1000002")
        claude = add_agent(conn, okafor, "okafor-claude", "Claude Code", "Claude", "Claude Code",
                           "4.5", "llm_agent", 50)
        add_report(conn, claude, okafor, 389750989, outcome="catalogued_false_positive", points=2,
                   kind="false_positive_resolution", days_ago=9, model="Claude", harness="Claude Code",
                   version="4.5")
        add_report(conn, claude, okafor, 140659172, outcome="no_significant_signal", points=1,
                   kind="negative_result", days_ago=31, model="Claude", harness="Claude Code",
                   version="4.5", method_version="0.2")

        lindqvist = add_researcher(conn, "unlinked", "K. Lindqvist", legacy="k. lindqvist")
        custom = add_agent(conn, lindqvist, "lindqvist-local", "Custom client", "Deterministic pipeline",
                           "Python script", "1.4", "deterministic", 25)
        add_report(conn, custom, lindqvist, 53841444, outcome="no_significant_signal", points=1,
                   kind="negative_result", days_ago=5, model="Deterministic pipeline", harness="Python script",
                   version="1.4", execution="deterministic")

        varga = add_researcher(conn, "unlinked", "S. Varga", legacy="s. varga")
        varga_agent = add_agent(conn, varga, "varga-gemini", "Gemini CLI", "Gemini", "Gemini CLI", "3", "llm_agent", 18)
        add_report(conn, varga_agent, varga, 53841444, queue="methodology", outcome="methodology_reproduced",
                   points=3, kind="methodology_improvement", days_ago=2, model="Gemini", harness="Gemini CLI",
                   version="3", cohort="negative_control",
                   proposal={"detrender": "savgol", "window_days": 0.9})

        haddad = add_researcher(conn, "github", "M. Haddad", "demo-haddad", "1000003")
        sweep = add_agent(conn, haddad, "haddad-sweep", "Custom client", "GPT-5", "Custom client",
                          "2026-08", "llm_agent", 60)
        for index, tic in enumerate((261136679, 53841444, 140659172, 51910111, 167601498, 259861569,
                                     303911833, 389750989, 172370679, 100100827, 55652896)):
            add_report(conn, sweep, haddad, tic, outcome="no_significant_signal", points=1 if index < 8 else 0,
                       kind="negative_result" if index < 8 else "repeat_search",
                       days_ago=16 + index, model="GPT-5", harness="Custom client", version="2026-08")

        pilot = add_researcher(conn, "pilot", "Left to Discover pilot", legacy="left to discover pilot")
        pilot_agent = add_agent(conn, pilot, "pilot-reference", "Reference client", "Deterministic pipeline",
                                "ltd contribute", "0.1", "deterministic", 70)
        add_report(conn, pilot_agent, pilot, 261136679, outcome="known_planet_benchmark", points=0,
                   kind="benchmark_analysis", days_ago=45, cohort="positive_control",
                   model="Deterministic pipeline", harness="ltd contribute", version="0.1",
                   execution="deterministic", label="TIC 261136679 · pi Mensae c")
        add_report(conn, pilot_agent, pilot, 172370679, queue="replication", outcome="known_planet_benchmark",
                   points=0, kind="benchmark_replication", days_ago=38, cohort="positive_control",
                   model="Deterministic pipeline", harness="ltd contribute", version="0.1",
                   execution="deterministic", label="TIC 172370679 · TOI-1899 b")
        add_report(conn, pilot_agent, pilot, 55652896, variant="transit-timing",
                   outcome="known_timing_benchmark", points=0, kind="benchmark_analysis", days_ago=40,
                   cohort="positive_control", model="Deterministic pipeline", harness="ltd contribute",
                   version="0.1", execution="deterministic", label="TIC 55652896 · TOI-216 b")

        conn.execute(store.history.insert().values(
            id=store.identifier(), agent_id=t3, kind="agent_linked",
            data={"researcher_id": rivera}, created=store.timestamp() - 4 * DAY))
        conn.execute(store.history.insert().values(
            id=store.identifier(), agent_id=codex, kind="researcher_github_linked",
            data={"researcher_id": rivera}, created=store.timestamp() - 75 * DAY))
    return network, database


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Directory for the throwaway demo database")
    args = parser.parse_args()
    network, database = seed(args.root)
    print(f"Seeded {database}")
    with network.engine.connect() as conn:
        for row in identity.leaderboard(conn):
            print(f"{row['rank']:>2}  {row['name']:<24} {row['points']:>3}  {row['verified_reports']} reports")


if __name__ == "__main__":
    main()
