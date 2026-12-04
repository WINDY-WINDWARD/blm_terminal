"""Fixed-port preflight identifies only BLM backend listeners."""

import socket

import main as backend_main


def test_blm_backend_executable_is_recognized():
    assert backend_main._is_blm_backend_process({
        "name": "blm-backend.exe",
        "cmdline": [],
        "cwd": "",
    })


def test_python_backend_script_from_repo_is_recognized():
    assert backend_main._is_blm_backend_process({
        "name": "python.exe",
        "cmdline": [
            "python",
            r"C:\projects\blm_projects\blm_terminal\backend\main.py",
        ],
        "cwd": r"C:\projects\blm_projects\blm_terminal",
    })


def test_python_uvicorn_from_backend_cwd_is_recognized():
    assert backend_main._is_blm_backend_process({
        "name": "python.exe",
        "cmdline": ["python", "-m", "uvicorn", "main:app"],
        "cwd": r"C:\projects\blm_projects\blm_terminal\backend",
    })


def test_foreign_processes_are_not_recognized():
    assert not backend_main._is_blm_backend_process({
        "name": "chrome.exe",
        "cmdline": ["chrome.exe"],
        "cwd": "",
    })
    assert not backend_main._is_blm_backend_process({
        "name": "python.exe",
        "cmdline": ["python", "-m", "uvicorn", "main:app"],
        "cwd": r"C:\other\backend",
    })
    assert not backend_main._is_blm_backend_process({
        "name": "notepad.exe",
        "cmdline": ["notepad.exe", r"C:\logs\blm-backend.log"],
        "cwd": "",
    })
    assert not backend_main._is_blm_backend_process({
        "name": "powershell.exe",
        "cmdline": ["powershell", "Get-Content", "blm-backend.log"],
        "cwd": "",
    })


def test_port_is_free_reports_bound_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        assert backend_main._port_is_free(port) is False
    finally:
        sock.close()


def test_foreign_port_owner_refuses_automatic_cleanup(monkeypatch):
    monkeypatch.setattr(backend_main, "_port_is_free", lambda port: False)
    monkeypatch.setattr(backend_main, "_port_owner_pids", lambda port: {1234})
    monkeypatch.setattr(
        backend_main,
        "_process_details",
        lambda pid: {
            "pid": pid,
            "name": "chrome.exe",
            "cmdline": ["chrome.exe"],
            "cwd": "",
        },
    )

    assert backend_main._ensure_fixed_port_available(4747) is False
