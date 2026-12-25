select * exclude (text_sha) from {{ ref('stg_vivino') }}
