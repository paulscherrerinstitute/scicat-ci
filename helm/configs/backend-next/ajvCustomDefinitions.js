keywords = [
  {
    keyword: 'setFullName',
    schema: false,
    modifying: true,
    validate: function (data, dataCxt) {
      data.name =
        data.givenName && data.familyName
          ? `${data.familyName}, ${data.givenName}`
          : data.givenName || data.familyName || data.name || undefined;
      return true;
    },
  },
  {
    keyword: 'setDateAvailable',
    schema: false,
    modifying: true,
    validate: function (data, dataCxt) {
      if (!data.publicationYear) {
        return false;
      }

      const dateAvailable = data.publicationYear.toString();
      const dateType = 'Available';
      if (
        !data.dates?.some(
          (d) => d.date === dateAvailable && d.dateType === dateType,
        )
      ) {
        data.dates ??= [];
        data.dates.push({ date: dateAvailable, dateType: dateType });
      }
      return true;
    },
  },
  {
    keyword: 'syncDatasetsMetadata',
    type: 'object',
    schema: false,
    modifying: true,
    async: true,
    validate: async function (data) {
      const pids = this.publishedData.datasetPids;
      const datasets = await this.datasetsService.findAll({
        where: { pid: { $in: pids } },
        limits: { limit: pids.length },
      });
      this.datasets = datasets;

      if (!data.creators?.length) {
        data.creators = mergeCreators(datasets);
      }
      if (!data.subjects?.length) {
        data.subjects = Array.from(
          new Set(datasets.flatMap((ds) => ds.keywords ?? [])),
        ).map((k) => ({ subject: k, lang: 'en' }));
      }
      data.sizes = [
        datasets.reduce((acc, ds) => acc + (ds.size ?? 0), 0).toString(),
      ];

      const datasetUrl = `${process.env['SCICAT_FRONTEND_URL']}/datasets/`;
      data.relatedItems = [
        ...(data.relatedItems ?? []).filter(
          (item) =>
            !item.relatedItemIdentifier?.relatedItemIdentifier?.startsWith(
              datasetUrl,
            ),
        ),
        ...pids.map((pid) => ({
          relatedItemType: 'Other',
          relationType: 'References',
          relatedItemIdentifier: {
            relatedItemIdentifierType: 'URL',
            relatedItemIdentifier: `${datasetUrl}${encodeURIComponent(pid)}`,
          },
        })),
      ];
      return true;
    },
  },
  {
    keyword: 'requireRetrievableDatasets',
    schema: false,
    errors: true,
    validate: function requireRetrievableDatasets() {
      requireRetrievableDatasets.errors = this.publishedData.datasetPids
        .filter(
          (pid) =>
            !this.datasets?.find((ds) => ds.pid === pid)?.datasetlifecycle
              ?.retrievable,
        )
        .map((pid) => ({
          keyword: 'requireRetrievableDatasets',
          message: `dataset '${pid}' is not retrievable`,
          params: { pid },
        }));
      return requireRetrievableDatasets.errors.length === 0;
    },
  },
];

function mergeCreators(datasets) {
  return Array.from(
    new Set(
      datasets.flatMap((ds) => {
        const owner = ds.owner ?? '';
        const commaSplit = owner.split(',');
        return commaSplit.length > 1 ? commaSplit : owner.split(';');
      }),
    ),
  ).flatMap((creator) => {
    const split = creator.trim().split(' ');
    if (split.length < 2) {
      return [];
    }
    const givenName = split[0];
    const familyName = split.at(-1);

    return {
      name: `${familyName}, ${givenName}`,
      givenName: givenName,
      familyName: familyName,
      affiliation: [
        {
          name: 'Paul Scherrer Institute',
          schemeUri: 'https://ror.org',
          affiliationIdentifier: 'https://ror.org/03eh3y714',
          affiliationIdentifierScheme: 'ROR',
        },
      ],
    };
  });
}

module.exports = {
  keywords,
};
