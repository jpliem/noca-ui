import os
import tempfile

# Set before noca_ui is imported, so that tests never touch a person's settings.
os.environ["NOCA_UI_CONFIG"] = tempfile.mkdtemp(prefix="noca-ui-test-")
