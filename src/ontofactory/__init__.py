"""ontofactory: AST graph + lifecycle ontology + decision routing, with PDD gates."""

import os

# Windows' CreateProcess and shutil.which look in the working folder before PATH unless this variable is set, so an
# agent's git.exe in the folder the factory runs from would start for every bare "git" (2026-12-06 review). A shift
# under Task Scheduler does not set it. Setting it here covers the whole process and the processes it starts.
os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")

__version__ = "0.2.0"
