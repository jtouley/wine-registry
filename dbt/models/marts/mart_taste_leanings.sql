-- What the person leans to and away from: axes, grapes, places, wineries and wines by kind of wine, tasting words, styles.
-- lean = sum(weight * push) / (sum(weight) + doubt), so that little evidence stays near 0. A place shares what is known of
-- it with the places around it, less with every step up or down the hierarchy.
{% set weights = var("recommendations")["taste"]["profile"] %}
with recursive paths as (
    select appellation_id, [appellation_id] as path from {{ ref('dim_appellations') }} where parent_id is null
    union all
    select n.appellation_id, list_append(p.path, n.appellation_id)
    from {{ ref('dim_appellations') }} as n
    inner join paths as p on p.appellation_id = n.parent_id
),

-- Only a country that was named itself reaches all over the country.
around as (
    select
        e.* replace (
            other.appellation_id as term,
            e.weight * pow(
                {{ weights["place_step"] }}, len(own.path) + len(other.path) - 2 * len(list_intersect(own.path, other.path))
            ) as weight,
            e.is_said and other.appellation_id = e.term as is_said
        )
    from {{ ref('int_taste_evidence') }} as e
    inner join paths as own on own.appellation_id = e.term
    inner join paths as other on len(list_intersect(own.path, other.path)) >= least(2, len(own.path))
    where e.about = 'place'
),

evidence as (
    select * from {{ ref('int_taste_evidence') }} where about not in ('place', 'notes')
    union all by name
    select * from around
)

select
    concat_ws(':', about, term, wine_kind) as leaning_id,
    about,
    term,
    wine_kind,
    round(
        sum(weight * push order by evidence_id) / (
            sum(weight order by evidence_id) + case about when 'axis' then {{ weights["doubt"]["axis"] }} else {{ weights["doubt"]["other"] }} end
        ), 4
    ) as lean,
    round(coalesce(sum(weight order by evidence_id) filter (where is_said and push > 0), 0), 3) as said_for,
    round(coalesce(sum(weight order by evidence_id) filter (where is_said and push < 0), 0), 3) as said_against,
    round(coalesce(sum(weight order by evidence_id) filter (where not is_said and push > 0), 0), 3) as inferred_for,
    round(coalesce(sum(weight order by evidence_id) filter (where not is_said and push < 0), 0), 3) as inferred_against,
    round(sum(weight order by evidence_id), 3) as weight,
    coalesce(list(evidence_id order by weight * push desc, evidence_id) filter (where push > 0), []) as speaks_for,
    coalesce(list(evidence_id order by weight * push, evidence_id) filter (where push < 0), []) as speaks_against
from evidence
group by about, term, wine_kind
