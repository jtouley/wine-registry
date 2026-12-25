with bottles as (
    select * from {{ ref('mart_cellar_current') }}
),

-- Wines a bottle is known to be now, or was to the last: one the owner re-identified is not asked about again.
known as (
    select *
    from {{ ref('int_wine_enriched') }}
    where wine_id in (select wine_id from {{ ref('int_bottle_states') }} where is_current)
),

-- Those with a bottle left. Nobody can look at the label of the others any more.
wines as (
    select * from known where wine_id in (select wine_id from bottles)
),

-- What is wrong with the stated grapes: not authorised by the appellation, where it lists any, or not in the ontology.
odd_grapes as (
    select w.wine_id, u.name as grape, 'is not a name the grape list knows' as problem
    from wines as w
    inner join {{ ref('int_wine_grapes') }} as g on g.wine_id = w.wine_id, unnest(g.unknown_names) as u (name)
    union all
    select w.wine_id, o.name, 'is not among the main grapes of ' || n.name
    from wines as w
    inner join {{ ref('dim_appellations') }} as n on n.appellation_id = w.appellation_id
    cross join unnest(w.grapes) as s (grape_id)
    inner join {{ staged('ontology_grapes') }} as o on o.grape_id = s.grape_id
    where w.grapes_basis = 'stated' and n.grapes <> [] and not o.is_blend and not list_contains(n.grapes, s.grape_id)
),

-- The bottle a photo belongs to, when it is only one.
photo_bottles as (
    select photo_sha256, any_value(bottle_id) as bottle_id, any_value(wine_id) as wine_id
    from {{ ref('int_bottle_states') }}
    where is_current
    group by photo_sha256
    having count(*) = 1
),

-- Photos of bottles, now or before, whose wines have no bottle left.
photos_of_the_gone as (
    select linked.photo_sha256
    from (select distinct photo_sha256, bottle_id from {{ ref('int_bottle_states') }}) as linked
    inner join {{ ref('int_bottle_states') }} as b on b.bottle_id = linked.bottle_id and b.is_current
    left join (select distinct wine_id from bottles) as here on here.wine_id = b.wine_id
    where linked.photo_sha256 is not null
    group by linked.photo_sha256
    having count(here.wine_id) = 0
),

photo_labels as (
    select
        photo_sha256,
        string_agg(concat_ws(' ', vintage, producer, appellation_label, cuvee), '; ' order by label_number)
            filter (where not_wine is null) as labels,
        bool_and(not_wine is not null) as shows_no_wine
    from {{ ref('stg_extractions') }}
    group by photo_sha256
),

photos as (
    select
        p.*,
        b.bottle_id,
        b.wine_id,
        nullif(l.labels, '') as labels,
        coalesce(l.shows_no_wine, false) as shows_no_wine,
        p.photo_sha256 in (select photo_sha256 from photos_of_the_gone) as is_of_the_gone,
        coalesce(p.near_duplicate_of in (select photo_sha256 from photos_of_the_gone), false) as is_like_the_gone
    from {{ ref('stg_photos') }} as p
    left join photo_bottles as b on b.photo_sha256 = p.photo_sha256
    left join photo_labels as l on l.photo_sha256 = p.photo_sha256
),

items as (
    select
        'unmatched_appellation' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        null as bottle_id,
        null as photo_sha256,
        case
            when appellation_label is null then display_name || ' has no appellation on record.'
            else '"' || appellation_label || '" (' || display_name || ') is not an appellation the ontology knows.'
        end as detail
    from known
    -- A name the ontology lacks can be added to it without the bottle, and puts the wine in dim_wines.
    where appellation_id is null and (appellation_label is not null or wine_id in (select wine_id from wines))
    union all by name
    select
        'unknown_vintage' as kind,
        'blocks_enrichment' as severity,
        w.wine_id,
        w.display_name || ' has neither a vintage nor NV on record, so '
        || case
            when d.window_source = 'none' then 'it has no drinking window.'
            else 'the peak years the owner stated cannot be compared with an ageing curve.'
        end as detail
    from wines as w
    inner join {{ ref('int_drink_windows') }} as d on d.wine_id = w.wine_id
    where w.vintage_status = 'unknown'
    union all by name
    select
        'missing_peak_year' as kind,
        'blocks_enrichment' as severity,
        w.wine_id,
        'The ' || d.missing_peak_year || ' year of the peak of ' || w.display_name || ' is missing: only '
        || d.a_stated_peak_year || ' was stated, as the ' || case d.missing_peak_year when 'last' then 'first' else 'last' end
        || ' year, and no ageing curve gives the other, so it has no drinking window.' as detail
    from wines as w
    inner join {{ ref('int_drink_windows') }} as d on d.wine_id = w.wine_id
    where d.missing_peak_year is not null
    union all by name
    select
        'grape_not_authorised' as kind,
        'check' as severity,
        wine_id,
        any_value(w.display_name) || ': ' || string_agg(g.grape || ' ' || g.problem, '; ' order by g.grape) || '.' as detail
    from odd_grapes as g
    inner join wines as w using (wine_id)
    group by wine_id
    union all by name
    select
        'unplaced_bottle' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no storage unit.' as detail
    from bottles
    where storage_unit is null
    union all by name
    select
        'missing_price' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no purchase price.' as detail
    from bottles
    where purchase_price_usd is null
    union all by name
    select
        'missing_merchant' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no shop.' as detail
    from bottles
    where merchant is null
    union all by name
    select
        'no_photo' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no photo.' as detail
    from bottles
    where photo_sha256 is null
    union all by name
    -- Two photos of a shelf or of a glass look alike without being the same bottle. The question matters while either of
    -- the two bottles is on record as being here.
    select
        'near_duplicate_photo' as kind,
        'check' as severity,
        wine_id,
        bottle_id,
        photo_sha256,
        'The photo of ' || coalesce(labels, 'a bottle nobody could read') || ' looks like an earlier one ('
        || left(near_duplicate_of, 12) || '): the same bottle twice?' as detail
    from photos
    where
        near_duplicate_of is not null and photo_role not in ('shelf_scan', 'pour_color')
        and not shows_no_wine and not (is_of_the_gone and is_like_the_gone)
    union all by name
    select
        'unread_photo' as kind,
        case when extraction_status = 'skipped' then 'missing_detail' else 'check' end as severity,
        wine_id,
        bottle_id,
        photo_sha256,
        case extraction_status
            when 'read' then unread_bottles || ' of the bottles in this group photo had no label that could be read.'
            when 'illegible' then 'Nothing could be read in this ' || photo_role || ' photo.'
            when 'refused' then 'The model declined to read this ' || photo_role || ' photo.'
            when 'failed' then 'Reading this ' || photo_role || ' photo failed; it can be read again.'
            else 'This ' || photo_role || ' photo was not read.'
        end as detail
    from photos
    -- The bottles nobody could read are on no record, so they are asked about even when the others are gone.
    where
        (extraction_status <> 'read' and not is_of_the_gone)
        or (extraction_status = 'read' and photo_role = 'haul_group' and unread_bottles > 0)
)

select
    kind || ':' || coalesce(photo_sha256, bottle_id, wine_id) as item_id,
    kind,
    severity,
    wine_id,
    bottle_id,
    photo_sha256,
    detail
from items
