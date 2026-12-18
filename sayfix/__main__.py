from . import dotenv

dotenv.load()  # before anything reads the environment

from .cli import main  # noqa: E402

raise SystemExit(main())
