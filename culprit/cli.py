"""The `culprit` command. Every part of the system is one subcommand, so all of them ship in one image."""

from __future__ import annotations

import argparse
import logging
import signal
import threading

import psycopg
import uvicorn
from prometheus_client import start_http_server

from culprit import ingest, replay, watch
from culprit.api import create_app
from culprit.config import settings
from culprit.store import migrate


def main() -> None:
    parser = argparse.ArgumentParser(prog="culprit", description="Finds the service that caused an outage.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup", help="create the database tables and Kafka topics that are missing")
    ingester = commands.add_parser("ingest", help="store telemetry from Kafka. Run as many as there are partitions")
    ingester.add_argument("--metrics-port", type=int, default=0, help="serve Prometheus metrics here")
    commands.add_parser("watch", help="open incidents and keep their reports up to date")
    commands.add_parser("api", help="serve the web page and the API")
    player = commands.add_parser("replay", help="play a recorded outage through Kafka")
    player.add_argument("recording", help="a name from examples/, or a path to a .csv.gz file")
    player.add_argument("--speed", type=float, default=60, help="times real time (default: 60)")
    player.add_argument("--alert", metavar="URL", default="", help="also send an alert to this Culprit API")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.command == "setup":
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            done = migrate(conn) + ingest.create_topics(settings)
        print(f"Created: {', '.join(done)}" if done else "Nothing to do")
    elif args.command == "ingest":
        if args.metrics_port:
            start_http_server(args.metrics_port)
        ingest.run(settings)
    elif args.command == "watch":
        stop = threading.Event()
        for name in (signal.SIGINT, signal.SIGTERM):
            signal.signal(name, lambda *_: stop.set())
        watch.run(settings, stop)
    elif args.command == "api":
        logging.info("The web page is at http://%s:%d", settings.host, settings.port)
        uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="warning")
    elif args.command == "replay":
        replay.replay(args.recording, settings, args.speed, args.alert.rstrip("/"))


if __name__ == "__main__":
    main()
