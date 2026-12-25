"""Hardware abstraction layer backends.

simulator  — physics model, no hardware (CI / laptop)
ni-daqmx   — NI PXI/cDAQ/USB-DAQ analog stimulus + acquisition
scpi       — SCPI-over-TCP bench instrument (Keysight/Tektronix/Rigol)
modbus     — Modbus TCP industrial controller (Emerson/PLC)
"""
from .modbus import ModbusDevice, ModbusException
from .scpi import SCPIDevice, SCPIError
from .simulator import SimulatedDAQ

__all__ = [
           "ModbusDevice",
           "ModbusException",
           "SCPIDevice",
           "SCPIError",
           "SimulatedDAQ",
]
