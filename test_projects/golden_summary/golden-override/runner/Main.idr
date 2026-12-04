module Main

import Test.Golden.RunnerHelper
import System

main : IO ()
main = do
  Just workspace <- getEnv "GITHUB_WORKSPACE" | Nothing => exitFailure
  goldenRunner' (workspace ++ "/test_projects/golden_summary/golden-override/fixtures") "build" ["Fixture" `atDir` "cases"]
