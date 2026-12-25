-- The remarks that stand, with the wines on record they are about (taste.remarks.standing in Python has the same rule): not
-- taken back, and not replaced by one that wasn't. Two computers can have noted the same words, or replaced the same remark:
-- then the later line counts, once.
with said as (
    select * from {{ ref('raw_taste_remarks') }} where not taken_back
),

standing as (
    select *
    from said
    where remark_id not in (select replaces from said where replaces is not null)
    qualify row_number() over (
        partition by coalesce(
            replaces,
            to_json([
                words, said_on::varchar, kind, about_kind, about::varchar, about_name, any_vintage::varchar, occasion, meant_for,
                said_by, corrects::varchar
            ])::varchar
        )
        order by recorded_at desc, remark_id desc
    ) = 1
),

names as (
    select
        wine_id,
        concat_ws(
            '|',
            {{ normalise("producer") }},
            {{ normalise("cuvee") }},
            coalesce(appellation_id, {{ normalise("appellation_label") }}),
            colour
        ) as wine
    from {{ ref('int_wine_enriched') }}
),

subjects as (
    select s.remark_id, s.about_kind, coalesce(s.any_vintage, false) as any_vintage, a.about
    from standing as s, unnest(s.about) as a (about)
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
)

select
    s.*,
    coalesce(w.wine_ids, []) as wine_ids
from standing as s
left join (select remark_id, list(wine_id order by wine_id) as wine_ids from wines group by remark_id) as w
    on w.remark_id = s.remark_id
