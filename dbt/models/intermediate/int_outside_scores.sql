-- How close each outside wine is to the palate. No row while no review has a vector to compare with the palate's: structure alone is
-- not the score that mart_recommendations promises.
with candidates as (
    select
        r.reference_id,
        r.producer,
        r.grape_id,
        r.colour,
        {{ cosine("r.structure_vector", "p.structure_vector") }} as structure_similarity,
        {{ cosine("e.embedding", "p.note_vector") }} as note_similarity
    from {{ ref('dim_reference_wines') }} as r
    cross join {{ ref('mart_palate') }} as p
    left join {{ ref('embeddings') }} as e on r.text_sha = e.text_sha
    where structure_similarity is not null
)

select
    reference_id,
    producer,
    grape_id,
    colour,
    structure_similarity,
    note_similarity,
    -- The average stands in for a wine without a review. Its order makes the sum the same on every run.
    {{ similarity_score(
        "structure_similarity",
        "coalesce(note_similarity, ("
        "select sum(a.note_similarity order by a.reference_id) / count(a.note_similarity) from candidates as a))"
    ) }} as score
from candidates
where exists (select 1 from candidates as b where b.note_similarity is not null)
