# Zed Editor Setup for flooz

This project is optimized for the [Zed editor](https://zed.dev/) with pre-configured settings, tasks, and debugging configurations.

## 🚀 Quick Start

1. **Install Zed**: Download from [zed.dev](https://zed.dev/)
2. **Open project**: `zed .` or File → Open Folder
3. **Start debugging**: Press `F4` to see available debug configurations
4. **Run tasks**: Press `Cmd+Shift+P` (Mac) or `Ctrl+Shift+P` (Linux/Windows) and type "task"

## 📁 Project Structure

```
flooz/
├── .zed/                      # Zed editor configuration
│   ├── settings.json          # Project-specific editor settings
│   ├── tasks.json             # Custom task definitions
│   └── debug.json             # Debug configurations
├── notebooks/                 # Jupyter notebooks
├── main.py                    # Main script
├── pyproject.toml             # Project dependencies and configuration
└── .venv/                     # Virtual environment (auto-activated)
```

## ⚙️ Configured Features

### Language Servers

Zed is pre-configured with:

- **basedpyright**: Type checking and IntelliSense (standard mode)
- **Ruff**: Fast linting and formatting
- **Mypy**: Additional type checking

#### Type Hints & IntelliSense

The project is configured to show:
- Function return type hints
- Variable type hints
- Parameter name hints in function calls

### Virtual Environment

Your `.venv` virtual environment is **automatically activated** when you:
- Open a new terminal in Zed
- Run tasks
- Start debugging

No need to manually activate!

### Format on Save

Code is automatically formatted with Ruff when you save a file. Customize this in `.zed/settings.json`:

```json
{
  "languages": {
    "Python": {
      "format_on_save": "off"  // Disable if preferred
    }
  }
}
```

## 🐛 Debugging

### Start Debugging

Press `F4` (or run `debugger: start` from command palette) to see available configurations:

#### Available Debug Configurations

1. **Debug Current File** - Debug the Python file currently open
2. **Debug with All Code** - Include library code in debugging
3. **Debug main.py** - Debug the main.py script
4. **Debug with Arguments** - Pass arguments to your script (select text first)

#### Setting Breakpoints

1. Click in the gutter (left of line numbers) to set a breakpoint
2. Right-click for advanced options (conditional, log points, etc.)

#### Example: Debug main.py

1. Open `main.py`
2. Set a breakpoint in the `main()` function
3. Press `F4` and select "Debug main.py"
4. Inspect variables and step through code


## ⚡ Tasks

Tasks are pre-configured commands you can run quickly. Access them via:
- Command palette: `task: spawn` (or `Cmd/Ctrl+Shift+P` then type "task")
- Rerun last task: `task: rerun`

### Available Tasks

| Task | Description |
|------|-------------|
| **Run Current File** | Execute the current Python file |
| **Lint with Ruff** | Check code for issues |
| **Lint with Ruff (Fix)** | Auto-fix linting issues |
| **Format with Ruff** | Format current file |
| **Type Check with Mypy** | Run mypy on current file |
| **Install Dependencies** | Run `uv sync` |
| **Add Dependency** | Add a package |
| **Add Dev Dependency** | Add a dev package |
| **Python REPL** | Open Python shell |
| **IPython REPL** | Open IPython shell |
| **Start Jupyter Lab** | Launch Jupyter Lab |
| **Start Jupyter Notebook** | Launch Jupyter Notebook |


## 🔧 Configuration Files

### `.zed/settings.json`

Project-specific Zed settings. Key configurations:
- Language server settings (basedpyright, Ruff)
- Virtual environment detection
- Debugger preferences
- File exclusions
- UI preferences

**Edit**: Zed: Open Project Settings

### `.zed/tasks.json`

Task definitions with commands, args, and environment variables.

**Variables available in tasks**:
- `$ZED_FILE` - Current file path
- `$ZED_WORKTREE_ROOT` - Project root
- `$ZED_SELECTED_TEXT` - Currently selected text
- And many more (see [Zed docs](https://zed.dev/docs/tasks))

**Edit**: Zed: Open Project Tasks

### `.zed/debug.json`

Debug configurations using the Debug Adapter Protocol (DAP).

Key fields:
- `label` - Name shown in debugger menu
- `adapter` - Debug adapter to use (Debugpy for Python)
- `request` - `launch` or `attach`
- `program` - Script to debug
- `module` - Python module to run (e.g., pytest)
- `args` - Command-line arguments
- `justMyCode` - Skip library code when debugging
- `env` - Environment variables

## 🎯 Workflow Examples

### Quick Script Development

1. Write code in `main.py` or new `.py` file
2. Set breakpoints where needed
3. `F4` → "Debug Current File"
4. Iterate and refine
5. Run final version with task

### Notebook Workflow

1. Start Jupyter: `task: spawn` → "Start Jupyter Lab"
2. Create notebooks in `notebooks/`
3. When you need to debug Python code:
   - Extract to `.py` file
   - Use Zed's debugger
   - Import back into notebook

### Data Analysis Pattern

1. Load data in notebook
2. Extract processing logic to `.py` module
3. Debug Python module in Zed
4. Import debugged module in notebook
5. Benefit from type hints and testing


## 🔍 Troubleshooting

### Virtual Environment Not Detected

1. Check `.venv` exists: `ls -la .venv`
2. Recreate if needed: `uv venv --python 3.14`
3. Restart Zed or reload window

### Language Server Not Working

1. Check Zed logs: `Zed: Open Log`
2. Check LSP logs: Click lightning bolt ⚡ in status bar
3. Restart language server: `Editor: Restart Language Server`
4. Verify `uv sync` completed successfully

### Debugger Not Starting

1. Ensure debugpy is installed: `uv sync --extra dev`
2. Check debug adapter logs: `Dev: Open Debug Adapter Logs`
3. Verify configuration in `.zed/debug.json`

### Tests Not Running

1. Ensure pytest is installed: `uv sync --extra dev`
2. Check PYTHONPATH includes `src/`: already configured in debug.json
3. Run tests in terminal to verify: `uv run pytest -v`

## 📚 Additional Resources

- [Zed Documentation](https://zed.dev/docs)
- [Zed Debugger Guide](https://zed.dev/docs/debugger)
- [Zed Python Guide](https://zed.dev/docs/languages/python)
- [Zed Tasks Documentation](https://zed.dev/docs/tasks)
- [Debug Adapter Protocol](https://microsoft.github.io/debug-adapter-protocol/)

## 💡 Pro Tips

1. **Multi-cursor editing**: `Cmd/Ctrl+D` to select next occurrence
2. **Command palette**: `Cmd/Ctrl+Shift+P` - your best friend
3. **Quick file open**: `Cmd/Ctrl+P`
4. **Symbol search**: `Cmd/Ctrl+Shift+O` to jump to functions/classes
5. **Project search**: `Cmd/Ctrl+Shift+F`
6. **Zen mode**: `Cmd/Ctrl+K Z` for distraction-free coding
7. **Rerun last task**: Bind `task::Rerun` to a key for quick iteration

## 🎨 Customization

All settings can be customized:
- **Project settings**: `.zed/settings.json` (this project only)
- **Global settings**: `Zed: Open Settings` (all projects)
- **Keybindings**: `Zed: Open Keymap`

Happy coding in Zed! 🚀
