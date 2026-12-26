-- What was bought and is not here yet. Nothing here is in mart_cellar_current, nor in what is made from it.
select
    b.bottle_id,
    b.order_id,
    b.wine_id,
    w.display_name,
    w.producer,
    w.cuvee,
    w.vintage,
    w.colour,
    w.colour_basis,
    w.country,
    w.region,
    coalesce(w.appellation_name, w.appellation_label) as appellation,
    w.grapes,
    b.merchant,
    b.purchase_date as ordered_on,
    b.expected_arrival,
    b.purchase_price_usd,
    b.shipping_usd,
    b.duties_usd,
    date '{{ var("as_of") }}' as as_of
from {{ ref('int_bottle_states') }} as b
left join {{ ref('int_wine_enriched') }} as w on w.wine_id = b.wine_id
where b.is_current and b.status = 'on_order'
