#!/bin/bash

# Sends the current SciCat metadata of one registered DOI to DataCite, with the same
# payload as the SciCat backend when registering it. Without --send it only prints the payload.
#
# Usage: ./resync_datacite.sh <dev|prod> <doi>
#        DATACITE_USERNAME=... DATACITE_TOKEN=... ./resync_datacite.sh <dev|prod> <doi> --send

set -euo pipefail

ENVIRONMENT=${1:-}
DOI=${2:?Usage: $0 <dev|prod> <doi> [--send]}
SEND=${3:-}

if [ "$ENVIRONMENT" == "dev" ]; then
    SCICAT_URL="https://scicat.development.psi.ch"
    DATACITE_URL="https://api.test.datacite.org"
    LANDING_PAGE_URL="https://oaipmh.development.psi.ch/detail/"
elif [ "$ENVIRONMENT" == "prod" ]; then
    SCICAT_URL="https://dacat.psi.ch"
    DATACITE_URL="https://api.datacite.org"
    LANDING_PAGE_URL="https://doi.psi.ch/detail/"
else
    echo "Unknown environment: $ENVIRONMENT"
    exit 1
fi

ENCODED_DOI=$(jq -rn --arg doi "$DOI" '$doi | @uri')

PUBLISHED_DATA=$(curl -sS --fail "$SCICAT_URL/api/v4/publisheddata/$ENCODED_DOI")

if [ "$(echo "$PUBLISHED_DATA" | jq -r '.status')" != "registered" ]; then
    echo "DOI $DOI is not registered in SciCat"
    exit 1
fi

# del(.. | nulls) leaves out the fields missing in SciCat, as the backend does:
# DataCite keeps their current value
PAYLOAD=$(echo "$PUBLISHED_DATA" | jq \
    --arg landingPage "$LANDING_PAGE_URL" '{
    data: {
        type: "dois",
        attributes: {
            event: "publish",
            doi: .doi,
            titles: [{ lang: "en", title: .title }],
            descriptions: ([{ description: .abstract, descriptionType: "Abstract", lang: "en" }] + (.metadata.descriptions // [])),
            publicationYear: .metadata.publicationYear,
            subjects: .metadata.subjects,
            creators: .metadata.creators,
            publisher: .metadata.publisher,
            contributors: .metadata.contributors,
            types: { resourceTypeGeneral: "Dataset", resourceType: .metadata.resourceType },
            relatedItems: .metadata.relatedItems,
            relatedIdentifiers: .metadata.relatedIdentifiers,
            language: .metadata.language,
            dates: .metadata.dates,
            sizes: .metadata.sizes,
            formats: .metadata.formats,
            rightsList: .metadata.rightsList,
            geoLocations: .metadata.geoLocations,
            fundingReferences: .metadata.fundingReferences,
            url: "\($landingPage)\(.doi | @uri)"
        }
    }
} | del(.. | nulls)')

echo "$PAYLOAD"

if [ "$SEND" == "--send" ]; then
    curl -sS --fail-with-body -X PUT \
        -u "$DATACITE_USERNAME:$DATACITE_TOKEN" \
        -H "Content-Type: application/vnd.api+json" \
        -d "$PAYLOAD" \
        "$DATACITE_URL/dois/$ENCODED_DOI"
fi
