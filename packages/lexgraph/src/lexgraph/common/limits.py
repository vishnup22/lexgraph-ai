"""Size limits shared across layers, so validation and processing agree on one value."""

# Largest source text accepted for processing. Larger inputs are quarantined at ingestion
# (documents.quality) and refused by text processors (citations.extract).
MAX_DOCUMENT_CHARS = 5_000_000

# Largest paragraph ordinal representable in a paragraph id (see common.ids grammar).
MAX_PARAGRAPH_ORDINAL = 999_999
