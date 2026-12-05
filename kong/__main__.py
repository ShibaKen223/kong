import sys


def run() -> None:
    args = sys.argv[1:]
    if args and args[0] == "apply-update":  # see kong/update.py: keep this working in every version
        from kong import update

        sys.exit(update.apply_main(args[1:]))

    from kong import cli

    if args and args[0] in cli.COMMANDS:
        cli.main(args)
    else:
        from kong import app

        app.main()


if __name__ == "__main__":
    run()
