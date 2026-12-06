from argparse import ArgumentParser

from . import run_ui


def main():
    parser = ArgumentParser("slurme", description="Terminal UI for Slurm: jobs, GPUs, history and logs")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="print the Slurm commands and internal events to the info panel")
    parser.add_argument(
        "-i",
        "--interval",
        help="Specify the interval in seconds to refresh the UI (0 disables auto refresh)",
        type=int,
        default=10,
    )
    parser.add_argument(
        "-r",
        "--history-range",
        help="Specify the time range of history jobs to load: 1 week, 1 month, 4 months or 1 year",
        type=str,
        default="1 week",
    )
    parser.add_argument(
        "-t",
        "--theme",
        choices=["slate", "frost", "classic", "light", "mono"],
        help="colour theme (default: $SLURME_THEME or classic); press T in the UI to try them",
    )
    args = parser.parse_args()
    run_ui(
        verbose=args.verbose,
        interval=args.interval,
        history_range=args.history_range,
        theme=args.theme,
    )


if __name__ == "__main__":
    main()
