"""Single source of truth for the release number.

Imported by the GUI footer, both PDF report builders and the CLI ``--version`` flag,
so a release only has to be bumped here (and recorded in CHANGELOG.md).

Semantic-ish versioning while in beta: the minor number moves when a release changes
what the checker computes or how the input is shaped; the patch number for fixes and
cosmetics.
"""

__version__ = '0.6.1'
VERSION = __version__

# Version of the project .json save format, independent of the release number.
# io_utils.write_project_csvs and main.py both refuse anything else.
PROJECT_FILE_VERSION = 1
