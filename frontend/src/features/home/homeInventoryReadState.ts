type ReadQuery = {
  data: unknown;
  isError: boolean;
  isFetching: boolean;
};

export type HomeInventoryReadState = {
  hasInventoryData: boolean;
  hasFoodsData?: boolean;
  hasFoodsError?: boolean;
  hasShoppingData: boolean;
  canSuggest: boolean;
  hasError: boolean;
  isFetching: boolean;
};

export function deriveHomeInventoryReadState(
  inventoryQueries: ReadQuery[],
  shoppingQuery: ReadQuery,
  foodQuery?: ReadQuery,
): HomeInventoryReadState {
  const queries = foodQuery
    ? [...inventoryQueries, foodQuery, shoppingQuery]
    : [...inventoryQueries, shoppingQuery];
  const hasInventoryData = inventoryQueries.every((query) => query.data !== undefined);
  const hasFoodsData = foodQuery ? foodQuery.data !== undefined : true;
  const hasFoodsError = foodQuery ? foodQuery.isError : false;
  const hasShoppingData = shoppingQuery.data !== undefined;
  const hasError = queries.some((query) => query.isError);
  return {
    hasInventoryData,
    hasFoodsData,
    hasFoodsError,
    hasShoppingData,
    hasError,
    isFetching: queries.some((query) => query.isFetching),
    canSuggest: hasInventoryData && hasFoodsData && hasShoppingData && !hasError,
  };
}
