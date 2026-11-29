"""系统日志里的自动任务只读状态。"""

from fastapi import APIRouter, Depends

import automatic_task_status
from local_http import require_local_request

router = APIRouter()


@router.get('/api/system-logs/automatic-tasks', dependencies=[Depends(require_local_request)])
def get_automatic_tasks():
    return {'items': automatic_task_status.snapshot()}
