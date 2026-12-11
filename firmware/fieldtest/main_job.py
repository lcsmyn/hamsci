"""Auto-start of the beacon job at power-up (MicroPython, transmit board).

Copy this file to the board under the name main.py to arm it:

    mpremote connect <port> cp main_job.py :main.py

and remove it to disarm:  mpremote connect <port> rm :main.py

The pause gives a computer time to stop it (Ctrl-C) before the job starts.
"""

import time

time.sleep(3)

import job

job.run()
