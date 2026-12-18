from pathlib import Path
import subprocess
import sys

def test_second_hop_wrapper_without_image_python(tmp_path):
    root = Path(__file__).resolve().parents[2]
    wrapper = root/'src/swelsp_python_wrapper.sh'
    bindir=tmp_path/'runtime/bin'; bindir.mkdir(parents=True)
    (bindir/'python3').symlink_to(sys.executable)
    second=tmp_path/'second'
    second.write_text('#!/usr/bin/env python3\nprint("second-hop-ok")\n')
    second.chmod(0o755)
    code='import subprocess; subprocess.run(['+repr(str(second))+'],check=True)'
    result=subprocess.run(['/bin/bash',str(wrapper),'-c',code],capture_output=True,text=True,
        env={'PATH':'/nonexistent', 'SWELSP_CONTAINER_PYTHON':str(bindir/'python3')})
    assert result.returncode==0, result.stderr
    assert result.stdout.strip()=='second-hop-ok'
    result=subprocess.run(['/bin/bash',str(wrapper),'-c',code],capture_output=True,text=True,env={'PATH':'/nonexistent'})
    assert result.returncode==127 and 'SWELSP_INFRA python_missing' in result.stderr
