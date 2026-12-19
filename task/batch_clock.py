from util.TimeUtil import create_time_service


def capture_offset(local):
    return str(create_time_service(use_local_time=local).get_timeoffset())


def worker_clock(offset, local):
    if not offset or local:
        return create_time_service(use_local_time=local)
    clock = create_time_service(use_local_time=True)
    clock.set_timeoffset(offset)
    clock.time_source = "batch"
    return clock
