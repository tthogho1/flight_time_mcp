"""Column definitions for the OAG schedule data (moved from read_s3_parquet.py).

The Parquet files have no column names (_COL_0 to _COL_52), so names are assigned in order
from the known schema.
"""

OAG_COLUMNS: tuple[str, ...] = (
    "CARRIER", "CARRIER_CD_ICAO", "FLTNO", "FLTSUFFX", "DEPAPT",
    "DEP_PORT_CD_ICAO", "DEPTERM", "DEPCITY", "DEPCTRY", "ARRAPT",
    "ARR_PORT_CD_ICAO", "ARRTERM", "ARRCITY", "ARRCTRY", "DEPTIM",
    "ARRTIM", "ARRDAY", "ELPTIM", "FLIGHT_DATE", "STOPS",
    "GENACFT", "INPACFT", "EQUIPMENT_CD_ICAO", "ACFTCHANGE", "SERVICE",
    "PX", "MEALS", "FRTCLASS", "TONS", "COMM10_50",
    "OPERATING", "GHOST", "DUPCARFL", "SAD", "SAD_NAME",
    "ACFT_OWNER", "RESTRICT", "DOMINT", "ROUTING", "LONGEST",
    "INTAPT", "DISTANCE", "GOVT_APP", "INFLTSERVICE", "SECUREFLT",
    "FIRST_CLASS_SEATS", "BUSINESS_CLASS_SEATS", "PREMIUM_ECONOMY_CLASS_SEATS",
    "ECONOMY_PLUS_CLASS_SEATS", "ECONOMY_CLASS_SEATS", "TOTAL_SEATS",
    "OAG_SCHEDULE_FINGERPRINT", "FILE_DATE",
)  # fmt: skip

EXPECTED_OAG_COLUMN_COUNT = 53

assert len(OAG_COLUMNS) == EXPECTED_OAG_COLUMN_COUNT  # noqa: S101 catch definition mistakes at import time
