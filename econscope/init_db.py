"""Create the database schema.

    python -m econscope.init_db          # create missing tables
    python -m econscope.init_db --reset  # DROP every table first, then create

--reset destroys all data and asks for confirmation unless --force is given.
"""

import argparse
import logging

from econscope.app import app
from econscope.models import db

logger = logging.getLogger('econscope')


def init_db(reset: bool = False, force: bool = False) -> None:
    with app.app_context():
        uri = app.config['SQLALCHEMY_DATABASE_URI']
        if reset:
            if not force:
                print(f"This will DROP every table in:\n  {uri}\n")
                if input("Type 'yes' to continue: ").strip().lower() != 'yes':
                    print("Aborted.")
                    return
            db.drop_all()
            logger.info("dropped all tables")
        db.create_all()
        logger.info("database tables ready at %s", uri)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reset', action='store_true', help='drop all tables first')
    parser.add_argument('--force', action='store_true', help='skip the confirmation prompt')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    init_db(reset=args.reset, force=args.force)
