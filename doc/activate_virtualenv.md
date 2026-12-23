# Activate the virtual environment

The planner runs from the Python virtual environment in `.venv` at the repository root. Activate it in each new terminal before you run a planner command. The folder is already on this machine. Activation only changes the current shell. It does not install packages, and it does not carry over to another terminal.

This computer is Ubuntu, and the shell is bash.

## Activate

From the repository root:

```bash
cd /home/arthur-emig/GitHub/mep-drill-planner
source .venv/bin/activate
```

`source` is required. Running `.venv/bin/activate` as a program starts a short-lived shell and leaves your terminal unchanged.

The prompt gains a `(.venv)` prefix when activation has worked. Confirm with:

```bash
which python
python -c "import sys; print(sys.executable)"
```

Both should print `/home/arthur-emig/GitHub/mep-drill-planner/.venv/bin/python`.

Then run a planner command, for example:

```bash
python -m src.ui
```

## Leave the environment

```bash
deactivate
```

The `(.venv)` prefix disappears, and `python` goes back to the system interpreter.

## If the folder is missing

`.venv/` is gitignored, so a fresh clone does not contain it. Create it once, from the repository root, then activate and install the planner dependency:

```bash
cd /home/arthur-emig/GitHub/mep-drill-planner
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

On this machine `python3` is Python 3.12.

## Keep it separate from ROS 2

Use one terminal for the planner, with `.venv` active. Use a different terminal for ROS 2 Jazzy and Gazebo, and leave `.venv` inactive there. `colcon` and `ros2` use the system Python that Jazzy was built for.

## Other shells

The same environment, activated with the script for that shell:

| Shell | Command |
| --- | --- |
| bash, zsh | `source .venv/bin/activate` |
| fish | `source .venv/bin/activate.fish` |
| Windows PowerShell | `.venv\Scripts\Activate.ps1` |
| Windows Command Prompt | `.venv\Scripts\activate.bat` |
