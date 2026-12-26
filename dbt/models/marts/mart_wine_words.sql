-- For each word of the outside wines, which wines have it.
with words as (
    select distinct
        wine_number,
        array_to_string(producer_words, ' ') as producer,
        unnest(producer_words || name_words || other_words) as word
    from {{ ref('mart_wine_names') }}
)

select
    word,
    cast(count(distinct producer) as integer) as producers,
    list(wine_number order by wine_number) as wine_numbers
from words
group by word
