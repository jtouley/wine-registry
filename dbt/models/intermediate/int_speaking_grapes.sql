-- The stated grape that speaks for a wine (it), for those where the grapes as they were stated don't make that plain.
-- whose_years is to be read after "The years are those of". Not needed where the grape that was stated first is the main part
-- of the wine and has the years, or where no share says otherwise.
with speaking as (
    select
        g.wine_id,
        g.colour,
        case when g.told_sparkling then 'sparkling ' when not g.told_sparkling then 'still ' else '' end as kind,
        m.stated,
        m.stated[1] as main,
        list_filter(m.stated, lambda s: s.grape_id = g.scope_id)[1] as it
    from {{ ref('int_wine_grape_styles') }} as g
    inner join {{ ref('int_wine_grapes') }} as m on g.wine_id = m.wine_id
    where g.told_by = 'grape'
)

select
    wine_id,
    list_transform(
        list_filter(stated, lambda s: s.share = it.share and s.name not in (it.name, main.name)), lambda s: s.name
    ) as as_much,
    it.name || coalesce(', ' || format('{:g}', it.share) || ' % of the wine', '')
    || case
        when it.name = main.name then ''
        when main.grape_id is null then ', because its main grape, "' || main.name || '", is not known'
        else ', because none are on file for a ' || kind || colour || ' wine of its main grape, ' || main.name
    end || '.'
    || coalesce(' There is as much of ' || nullif(array_to_string(as_much, ' and of '), '') || '.', '') as whose_years
from speaking
where
    it.name <> main.name
    or it.share < {{ var("main_grape_from") }}
    or as_much <> []
    or it.place > list_min(list_transform(stated, lambda s: s.place))
