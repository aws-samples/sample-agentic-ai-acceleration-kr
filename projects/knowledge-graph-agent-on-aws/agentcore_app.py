"""AgentCore Runtime entrypoint shim.

`agentcore configure --entrypoint agentcore_app.py` needs a top-level script;
the real app lives in kgagent/app.py.
"""

from kgagent.app import app

if __name__ == "__main__":
    app.run()
