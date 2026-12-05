"""Version numbers for EMail.

Numbering works like Vision Studio's: APP_VERSION is the release number and changes only
when Luis names a new one (26.1, 26.2 ... 27.0). BUILD_NUMBER goes up by one with every
update and starts again at 0 with a new version.
"""

APP_NAME = "EMail"
APP_VERSION = "26.0"
BUILD_NUMBER = 11
BUILD_DATE = "2026-12-04"
FULL_VERSION = f"{APP_VERSION} build {BUILD_NUMBER}"
FILE_VERSION = f"{APP_VERSION}.{BUILD_NUMBER}.0"  # used by the installer and the .exe details
