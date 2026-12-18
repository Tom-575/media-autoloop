@echo off
cd /d "E:\project\OPC\media_operation"
"C:\Users\Administrator\python-sdk\python3.13.2\python.exe" -m media_op.scheduler tick >> "E:\project\OPC\media_operation\test-artifacts\harvest\scheduler\tick.log" 2>&1
