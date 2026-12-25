-- The remarks that count: not taken back, and not replaced by one that wasn't taken back (remarks.standing in Python has
-- the same rule), each with the wines on record that it is about. A remark about a winery or about a wine whatever its
-- vintage takes in the bottles bought later.
with said as (
    select * from {{ ref('raw_taste_remarks') }} where not taken_back
),

names as (
    select
        wine_id,
        {{ normalise("producer") }} as producer,
        concat_ws('|', {{ normalise("producer") }}, {{ normalise("cuvee") }}, coalesce(appellation_id, {{ normalise("appellation_label") }}), colour)
            as wine
    from {{ ref('int_wine_enriched') }}
),

subjects as (
    select s.remark_id, s.about_kind, coalesce(s.any_vintage, false) as any_vintage, a.about
    from said as s, unnest(s.about) as a (about)
),

wines as (
    select s.remark_id, b.wine_id
    from subjects as s
    inner join {{ ref('int_bottle_states') }} as b on b.bottle_id = s.about and b.is_current
    where s.about_kind = 'bottle'
    union
    select s.remark_id, other.wine_id
    from subjects as s
    inner join names as own on own.wine_id = s.about
    inner join names as other on other.wine_id = own.wine_id or (s.any_vintage and other.wine = own.wine)
    where s.about_kind = 'wine'
    union
    select s.remark_id, n.wine_id
    from subjects as s
    inner join names as n on n.producer = {{ normalise("s.about") }}
    where s.about_kind = 'winery'
)

select
    s.*,
    coalesce(w.wine_ids, []) as wine_ids
from said as s
left join (select remark_id, list(wine_id order by wine_id) as wine_ids from wines group by remark_id) as w
    on w.remark_id = s.remark_id
where s.remark_id not in (select replaces from said where replaces is not null)
