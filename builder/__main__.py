import os

import uvicorn

port = int(os.getenv("KB_PORT", "8100"))
print(f"\n  Knowledge Builder: http://127.0.0.1:{port}   (Ctrl+C stops it)\n")
uvicorn.run("builder.app:app", host="127.0.0.1", port=port, log_level="warning")
