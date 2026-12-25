-- Every outside wine in one shape. A column a source doesn't have is null.
with wines as (
    select * from {{ ref('int_winemag_wines') }}
    union all by name
    select * from {{ ref('int_xwines_wines') }}
    union all by name
    select * from {{ ref('int_vivino_wines') }}
)

select *, sha256(note_text) as text_sha
from wines
