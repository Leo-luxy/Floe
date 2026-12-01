cask "floe" do
  arch arm: "arm64", intel: "x64"

  version "2.3.0"
  sha256 arm:   "56296c370ebbbd730c7c86700bf8346b5b5a73a352c6f2ee74bc21baa2d51110",
         intel: "4309dd5c911cb1b9a9b230f2f7ff9a7f1f64ac0ac41741a44249d0113cefed6a"

  url "https://github.com/Leo-luxy/Floe/releases/download/v#{version}/Floe-v#{version}-macos-#{arch}.dmg"
  name "Floe"
  desc "Modern cross-platform quantitative stock screening, backtesting, and AI research workbench"
  homepage "https://github.com/Leo-luxy/Floe"

  livecheck do
    url :url
    strategy :github_latest
  end

  depends_on macos: :big_sur

  app "Floe.app"
  binary "#{appdir}/Floe.app/Contents/MacOS/floe"

  postflight_steps do
    # 开源免付费公证分发：自动移除浏览器/下载产生的隔离扩展属性，使普通用户双击即可直接启动
    run "/usr/bin/xattr", args: ["-cr", "{{appdir}}/Floe.app"], must_succeed: false
  end

  zap trash: [
    "~/Library/Application Support/Floe",
    "~/Library/Preferences/io.github.leoluxy.floe.plist",
    "~/Library/Saved Application State/io.github.leoluxy.floe.savedState",
  ]
end
