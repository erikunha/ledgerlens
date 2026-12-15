"""Run a scoped investigation, follow public progress and authorize a pending review from a local terminal."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from functools import partial
from pathlib import Path

from ledgerlens.multiagent.profile import LANGUAGE, ProfileError, load_profile
from ledgerlens.multiagent.service import REVIEWER, Conflict, InvestigationService, NotFound, Principal
from ledgerlens.multiagent.workbench import WorkbenchError, open_workbench, resolve_workbench_scope

DEMO_ACCOUNT = "C-0412"


def _parser():
    parser = argparse.ArgumentParser(description="Investigar um pagamento, acompanhar o grafo e revisar o parecer.")
    actions = parser.add_subparsers(dest="command", required=True)
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument("--thread", required=True)
    options.add_argument("--profile", choices=[LANGUAGE], default=LANGUAGE)
    options.add_argument("--profile-manifest", type=Path)
    options.add_argument("--format", choices=["stream", "json"], default="stream")
    options.add_argument("--demo-account", help="Synthetic account for the local demo.")
    options.add_argument("--live", action="store_true", help="Use the provider configured by the operator.")
    run = actions.add_parser("start", parents=[options])
    choice = run.add_mutually_exclusive_group(required=True)
    choice.add_argument("--case", dest="case_id")
    choice.add_argument("--question")
    run.add_argument("--strategy", choices=["react", "plan-execute"], default="react")
    actions.add_parser("inspect", parents=[options])
    events = actions.add_parser("events", parents=[options])
    events.add_argument("--after", type=int, default=0)
    review = actions.add_parser("review", parents=[options])
    review.add_argument("--interrupt", required=True)
    review.add_argument("--revision", required=True, type=int)
    review.add_argument("--decision", choices=["approve", "edit", "reject"], required=True)
    review.add_argument("--text", help="Edited proposal text.")
    return parser


def _display(payload):
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def _identity(args):
    if not args.live:
        return Principal("offline-demo", args.demo_account or DEMO_ACCOUNT, REVIEWER)
    if args.demo_account or os.environ.get("LEDGERLENS_OFFLINE") == "1":
        raise ValueError("modo_incompativel")
    account, role = os.environ.get("LEDGERLENS_REVIEW_ACCOUNT"), os.environ.get("LEDGERLENS_REVIEW_ROLE")
    if not account or not role:
        raise NotFound()
    # In the local CLI the host account and operator-provided settings are the trust boundary.
    try:
        import pwd

        subject = pwd.getpwuid(os.geteuid()).pw_name
    except ImportError:
        subject = getpass.getuser()
    return Principal(subject, account, role)


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        principal = _identity(args)
        profile = load_profile(args.profile_manifest)
        model = None
        if args.live and args.command in {"start", "review"}:
            if not os.getenv("OPENAI_API_KEY") or not os.getenv("LEDGERLENS_REVIEW_MODEL"):
                raise ValueError("provedor_nao_configurado")
            from langchain_openai import ChatOpenAI

            model = ChatOpenAI(model=os.environ["LEDGERLENS_REVIEW_MODEL"], temperature=0)
        service = InvestigationService(
            None, partial(open_workbench, profile), locale=profile.language, model=model
        )
        emit = _display if args.format == "stream" else None
        if args.command == "start":
            projection = service.start(
                principal,
                args.thread,
                case_id=args.case_id,
                question=args.question,
                strategy=args.strategy,
                on_event=emit,
            )
        elif args.command == "review":
            text = args.text
            if args.decision == "edit" and text is None and sys.stdin.isatty():
                print("Novo texto do parecer:", file=sys.stderr)
                text = input()
            projection = service.review(
                principal, args.thread, args.interrupt, args.revision, args.decision, text,
                on_event=emit, validate_scope=partial(resolve_workbench_scope, profile),
            )
        elif args.command == "events":
            events = service.events(principal, args.thread, after=args.after)
            if args.format == "json":
                _display(events)
            else:
                for event in events:
                    _display(event)
            return 0
        else:
            projection = service.inspect(principal, args.thread)
        _display(projection)
        return 0
    except (NotFound, Conflict) as exc:
        code = str(exc)
    except (ProfileError, WorkbenchError):
        code = "perfil_ou_caso_indisponivel"
    except (ValueError, OSError) as exc:
        safe = {
            "modo_incompativel",
            "provedor_nao_configurado",
            "pergunta_invalida",
            "edicao_invalida",
            "edicao_inesperada",
            "decisao_invalida",
            "estrategia_invalida",
        }
        code = str(exc) if str(exc) in safe else "entrada_ou_armazenamento_invalido"
    except Exception:
        code = "investigacao_indisponivel"
    print(json.dumps({"error": code}), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
