import asyncio
import os
import sys
from typing import AsyncGenerator, Tuple, List, Union, Optional, Dict, Any

IS_WINDOWS = sys.platform == "win32"

async def run_cmd(
    cmd: Union[str, List[str]], 
    shell: bool = False,
    timeout: float = 30.0,
    input_data: Optional[Union[str, bytes]] = None
) -> Tuple[int, str, str]:
    """
    비동기 명령어 실행 함수
    반환값: (returncode, stdout, stderr)
    """
    try:
        if isinstance(cmd, list) and shell:
            cmd_str = " ".join(cmd)
        elif isinstance(cmd, str) and not shell:
            # shlex.split은 Windows에서 약간 다르게 동작할 수 있으므로
            import shlex
            cmd = shlex.split(cmd, posix=not IS_WINDOWS)
            cmd_str = ""
        else:
            cmd_str = cmd if isinstance(cmd, str) else " ".join(cmd)

        stdin_param = asyncio.subprocess.PIPE if input_data is not None else None

        if shell or isinstance(cmd, str):
            proc = await asyncio.create_subprocess_shell(
                cmd if isinstance(cmd, str) else cmd_str,
                stdin=stdin_param,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
        else:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=stdin_param,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )

        in_bytes = None
        if input_data is not None:
            in_bytes = input_data.encode("utf-8") if isinstance(input_data, str) else input_data

        stdout, stderr = await asyncio.wait_for(proc.communicate(input=in_bytes), timeout=timeout)
        return (
            proc.returncode if proc.returncode is not None else -1,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace")
        )
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        return (-1, "", "명령어 실행 시간 초과 (Timeout)")
    except Exception as e:
        return (-1, "", f"명령 실행 실패: {str(e)}")


async def run_cmd_stream(
    cmd: Union[str, List[str]],
    shell: bool = True,
    result_holder: Optional[Dict[str, Any]] = None
) -> AsyncGenerator[str, None]:
    """
    실시간으로 표준 출력 및 표준 에러를 한 줄씩 스트리밍하는 비동기 제너레이터
    apt update, apt upgrade 등 긴 작업에 사용됨.
    """
    cmd_str = cmd if isinstance(cmd, str) else " ".join(cmd)

    # non-interactive apt 환경변수 세팅
    env = os.environ.copy()
    env["DEBIAN_FRONTEND"] = "noninteractive"
    env["PYTHONUNBUFFERED"] = "1"

    proc = None
    try:
        proc = await asyncio.create_subprocess_shell(
            cmd_str,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env
        )

        if proc.stdout:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                decoded = line.decode("utf-8", errors="replace")
                yield decoded

        returncode = await proc.wait()
        if result_holder is not None:
            result_holder["returncode"] = returncode
        yield f"\n[Process exited with code {returncode}]\n"
    except Exception as e:
        if result_holder is not None:
            result_holder["returncode"] = -1
        yield f"\n[Execution error: {str(e)}]\n"
    finally:
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
            except Exception:
                pass

