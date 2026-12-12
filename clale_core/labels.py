"""Štítky jistoty údajů (CLALE 3.0, oddíl IV.E)."""
CONFIRMED = "CONFIRMED"
VERIFIED = "VERIFIED"
INFERRED = "INFERRED"
PREDICTED = "PREDICTED"
UNKNOWN = "UNKNOWN"
ALL = (CONFIRMED, VERIFIED, INFERRED, PREDICTED, UNKNOWN)
# Štítky, které smí nést jen fakt doložený zdrojem. Predikce je nesmí nikdy dostat.
FACT_LABELS = (CONFIRMED, VERIFIED)
