-- What each wine is called: its maker, its place, its classification and its cuvée, and its grape where they don't say it.
with fillers as (
    select list(word order by word) as words
    from {{ ref('ontology_label_words') }}
    where role = 'grape_filler'
)

select
    c.wine_id,
    -- Of a page's only one that the ontology knows: a page can write anything there, and a name is no place for it.
    case when not (c.has_grapes_of_a_page and g.unknown_names <> []) then g.only_name end as grape,
    concat_ws(' ', c.producer, c.appellation_label, c.classification, c.cuvee, '') as said,
    string_split({{ normalise("grape") }}, ' ') as grape_words,
    -- What tells the grape in a name: its first and its last word ("Barbera d'Asti", "Verduno Pelaverga"), but no
    -- colour or other word that many grapes share. One in the middle is mostly a "d" or a "de".
    list_filter(
        [grape_words[1], grape_words[-1]], lambda w: w <> '' and not list_contains(f.words, w)
    ) as telling_words,
    -- The whole name is compared in any alphabet; normalise leaves only the Latin one.
    list_has_any(string_split({{ normalise("said") }}, ' '), telling_words)
    or contains({{ name_key("said") }}, {{ name_key("grape") }}) as says_the_grape,
    concat_ws(' ', c.producer, c.cuvee, c.appellation_label, '') as words_beside_the_tier,
    concat_ws(
        ' ',
        coalesce(
            nullif(
                concat_ws(
                    ' ',
                    c.producer,
                    coalesce(c.appellation_label, n.name),
                    -- As in the wine's id: not when the names say it already, nor a classification of estates, which
                    -- normalise leaves out.
                    case
                        when
                            {{ normalise("c.classification") }} <> ''
                            and not list_has_all(
                                string_split({{ normalise("words_beside_the_tier") }}, ' '),
                                string_split({{ normalise("c.classification") }}, ' ')
                            )
                            then c.classification
                    end,
                    -- A label may print the climat with the appellation. A name in another alphabet normalises to nothing.
                    case
                        when
                            {{ normalise("c.cuvee") }} <> ''
                            and contains(
                                ' ' || {{ normalise("coalesce(c.appellation_label, '')") }} || ' ',
                                ' ' || {{ normalise("c.cuvee") }} || ' '
                            )
                            then null
                        else c.cuvee
                    end
                ),
                ''
            ),
            c.wine_id
        ),
        -- Often only the grape tells two wines of one maker, place and year apart, also when both are called
        -- "Estate Grown".
        case when not says_the_grape then grape end
    ) as full_name,
    concat_ws(
        ' ',
        case when c.vintage_status = 'non_vintage' then 'NV' else cast(c.vintage as varchar) end,
        full_name
    ) as display_name
from {{ ref('int_wine_facts') }} as c
cross join fillers as f
left join {{ ref('int_wine_grapes') }} as g on c.wine_id = g.wine_id
left join {{ ref('int_wine_appellations') }} as r on c.wine_id = r.wine_id
left join {{ ref('ontology_appellations') }} as n on r.appellation_id = n.appellation_id
