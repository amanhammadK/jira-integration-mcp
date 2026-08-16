module.exports = {
  transform: { "^.+\\.ts$": ["ts-jest", { useESM: false, tsconfig: { module: "CommonJS" } }] },
  testMatch: ["**/__tests__/**/*.test.ts"],
  moduleNameMapper: { "^(\\.{1,2}/.*)\\.js$": "$1" },
};
